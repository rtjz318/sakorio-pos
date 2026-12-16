import { HttpClient, HttpHeaders } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { environment } from '../../environments/environment';
import { LeasedPrintJob, runIpadPrintJob } from './ipad-printer-job-runner';
import { Xp80tPrinterService } from './xp80t-printer.service';

export interface TabletPrinterProfile {
  id: string;
  name: string;
  token: string;
  deviceId: string;
  deviceName: string;
}

export const TABLET_PRINTER_PROFILES_STORAGE_KEY = 'sakorio.printerProfiles.v2';

export interface IpadPrinterWorkerStatus {
  running: boolean;
  configured: boolean;
  nativePrinterAvailable: boolean;
  connected: boolean;
  lastHeartbeatAt: string | null;
  lastPrintedJobId: number | null;
  firstSlip?: { orderId: number; beforeSendMs: number; bluetoothMs: number };
  lastError: string | null;
}

const EMPTY_STATUS: IpadPrinterWorkerStatus = {
  running: false,
  configured: false,
  nativePrinterAvailable: false,
  connected: false,
  lastHeartbeatAt: null,
  lastPrintedJobId: null,
  lastError: null,
};

@Injectable({ providedIn: 'root' })
export class IpadPrinterWorkerService {
  private readonly http = inject(HttpClient);
  private readonly printer = inject(Xp80tPrinterService);
  private readonly apiUrl = environment.apiUrl.replace(/\/$/, '');
  private readonly profiles = new Map<string, TabletPrinterProfile>();
  private readonly timers = new Map<string, ReturnType<typeof setInterval>>();
  private readonly busyProfiles = new Set<string>();
  private readonly pendingWake = new Set<string>();
  // A lost completion response can cause the same job to be leased again.
  // Remember successful native writes, not attempts, for this app session.
  private readonly sentJobs = new Map<number, number>();
  private readonly paidAt = new Map<number, number>();

  readonly profileStatuses = signal<Record<string, IpadPrinterWorkerStatus>>({});
  readonly status = signal<IpadPrinterWorkerStatus>({ ...EMPTY_STATUS });

  // Local labels never enter the order queue. Keep agent tokens inside the worker.
  labelPrinters() {
    return Array.from(this.profiles.values(), ({ id, name, deviceName }) => ({
      id, name, deviceName, ready: !!this.profileStatuses()[id]?.running && !!this.profileStatuses()[id]?.connected,
    }));
  }

  async printLabel(profileId: string, bytes: Uint8Array): Promise<void> {
    const profile = this.profiles.get(profileId);
    if (!profile || !this.profileStatuses()[profileId]?.running ||
        !(await this.printer.refreshStatus(profile.deviceId)).connected) {
      throw new Error('Printer unavailable');
    }
    // Job 0 is local only; never acknowledge or retry it as an order.
    await this.printer.printEscPos(0, bytes, profile.deviceId);
  }

  configureProfiles(profiles: TabletPrinterProfile[]): void {
    const nextIds = new Set(profiles.map((profile) => profile.id));
    for (const existingId of this.profiles.keys()) {
      if (!nextIds.has(existingId)) this.stopProfile(existingId);
    }
    this.profiles.clear();
    const statuses = { ...this.profileStatuses() };
    for (const profile of profiles) {
      const normalized = normalizeProfile(profile);
      this.profiles.set(normalized.id, normalized);
      statuses[normalized.id] = {
        ...(statuses[normalized.id] || EMPTY_STATUS),
        configured: Boolean(normalized.token && normalized.deviceId),
        nativePrinterAvailable: this.printer.isNativeAvailable,
      };
    }
    for (const profileId of Object.keys(statuses)) {
      if (!nextIds.has(profileId)) delete statuses[profileId];
    }
    this.profileStatuses.set(statuses);
    this.refreshAggregateStatus();
  }

  startAll(intervalMs = 3000): void {
    for (const profileId of this.profiles.keys()) this.startProfile(profileId, intervalMs);
  }

  startProfile(profileId: string, intervalMs = 3000): void {
    const profile = this.profiles.get(profileId);
    if (!profile?.token || !profile.deviceId) {
      this.patchProfileStatus(profileId, {
        lastError: 'Printer profile requires both a paired device and printer-agent token.',
      });
      return;
    }
    if (!this.printer.isNativeAvailable) {
      this.patchProfileStatus(profileId, {
        nativePrinterAvailable: false,
        lastError: 'Bluetooth ESC/POS printer plugin is not available in this build.',
      });
      return;
    }
    if (this.timers.has(profileId)) return;
    this.patchProfileStatus(profileId, {
      running: true,
      configured: true,
      nativePrinterAvailable: true,
      lastError: null,
    });
    const timer = setInterval(
      () => void this.runOnce(profileId),
      Math.max(1000, intervalMs),
    );
    this.timers.set(profileId, timer);
    this.wakeProfile(profileId);
  }

  stopAll(): void {
    for (const profileId of [...this.timers.keys()]) this.stopProfile(profileId);
  }

  stopProfile(profileId: string): void {
    const timer = this.timers.get(profileId);
    if (timer) clearInterval(timer);
    this.timers.delete(profileId);
    this.pendingWake.delete(profileId);
    this.patchProfileStatus(profileId, { running: false });
  }

  // Notifications are only hints. Always let the server lease eligible jobs.
  wake(paidOrderId?: number): void {
    if (this.timers.size && paidOrderId && !this.paidAt.has(paidOrderId)) {
      this.paidAt.set(paidOrderId, performance.now());
      if (this.paidAt.size > 64) this.paidAt.delete(this.paidAt.keys().next().value!);
    }
    for (const id of this.timers.keys()) this.wakeProfile(id);
  }

  private wakeProfile(id: string): void {
    if (this.busyProfiles.has(id)) this.pendingWake.add(id);
    else void this.runOnce(id);
  }

  async runOnce(profileId: string): Promise<number> {
    const profile = this.profiles.get(profileId);
    if (!profile || this.busyProfiles.has(profileId)) return 0;
    this.busyProfiles.add(profileId);
    try {
      await this.ensureConnected(profile);
      const jobs = await this.leaseJobs(profile);
      // The lease endpoint updates last_seen_at even for an empty queue.
      this.patchProfileStatus(profileId, { lastHeartbeatAt: new Date().toISOString() });
      let prepCompleted = false;
      for (const job of jobs) {
        const completed = await this.printJob(profile, job);
        if (completed && (job.job_type === 'kitchen_receipt' || job.job_type === 'bar_receipt')) {
          prepCompleted = true;
        }
      }
      // The last prep acknowledgement unlocks both copies, possibly on another printer.
      if (prepCompleted) this.wake();
      else if (jobs.length === 5 && this.timers.has(profileId)) this.pendingWake.add(profileId);
      return jobs.length;
    } catch (error) {
      if (typeof error === 'object' && error !== null && 'status' in error && error.status === 401) {
        // A revoked token will never recover on a timer. Leave other printers running.
        if (this.profiles.get(profileId) === profile) {
          this.stopProfile(profileId);
          this.patchProfileStatus(profileId, {
            lastHeartbeatAt: null,
            lastError: 'Printer access was rejected. Pair this printer again in Settings → Printing.',
          });
        }
        return 0;
      }
      this.patchProfileStatus(profileId, {
        connected: false,
        lastError: errorMessage(error, 'Tablet printer worker failed.'),
      });
      return 0;
    } finally {
      this.busyProfiles.delete(profileId);
      if (this.pendingWake.delete(profileId) && this.timers.has(profileId)) {
        void this.runOnce(profileId);
      }
    }
  }

  private async ensureConnected(profile: TabletPrinterProfile): Promise<void> {
    const current = await this.printer.refreshStatus(profile.deviceId);
    if (current.connected) {
      this.patchProfileStatus(profile.id, { connected: true, lastError: null });
      return;
    }
    const connected = await this.printer.connect(profile.deviceId);
    if (!connected.connected) {
      throw new Error(`Could not connect ${profile.name} to ${profile.deviceName}.`);
    }
    this.patchProfileStatus(profile.id, { connected: true, lastError: null });
  }

  private async leaseJobs(profile: TabletPrinterProfile): Promise<LeasedPrintJob[]> {
    return firstValueFrom(
      this.http.post<LeasedPrintJob[]>(
        `${this.apiUrl}/printer-agent/jobs/lease?limit=5`,
        {},
        { headers: this.headers(profile) },
      ),
    );
  }

  private async printJob(profile: TabletPrinterProfile, job: LeasedPrintJob): Promise<boolean> {
    const result = await runIpadPrintJob(job, {
      printEscPos: async (jobId, bytes) => {
        if (this.sentJobs.get(jobId) === job.order_id) return;
        const started = performance.now();
        await this.printer.printEscPos(jobId, bytes, profile.deviceId);
        this.sentJobs.set(jobId, job.order_id);
        if (this.sentJobs.size > 512) this.sentJobs.delete(this.sentJobs.keys().next().value!);
        const paid = this.paidAt.get(job.order_id);
        if (paid !== undefined && started >= paid && job.payload?.receipt_type !== 'UNPAID BILL' &&
            this.profileStatuses()[profile.id]?.firstSlip?.orderId !== job.order_id) {
          this.patchProfileStatus(profile.id, {
            firstSlip: {
              orderId: job.order_id,
              beforeSendMs: Math.round(started - paid),
              bluetoothMs: Math.round(performance.now() - started),
            },
          });
        }
      },
      complete: (jobId, leaseToken) =>
        firstValueFrom(
          this.http.post(
            `${this.apiUrl}/printer-agent/jobs/${jobId}/complete`,
            { lease_token: leaseToken },
            { headers: this.headers(profile) },
          ),
        ).then(() => undefined),
      fail: (jobId, leaseToken, error) =>
        firstValueFrom(
          this.http.post(
            `${this.apiUrl}/printer-agent/jobs/${jobId}/fail`,
            { lease_token: leaseToken, error },
            { headers: this.headers(profile) },
          ),
        ).then(() => undefined),
    });
    if (result.printed) {
      this.patchProfileStatus(profile.id, {
        connected: true,
        lastPrintedJobId: job.id,
        lastError: null,
      });
    } else {
      this.patchProfileStatus(profile.id, { lastError: result.error });
    }
    return result.printed;
  }

  private headers(profile: TabletPrinterProfile): HttpHeaders {
    return new HttpHeaders({
      'Content-Type': 'application/json',
      'X-Printer-Agent-Token': profile.token,
    });
  }

  private patchProfileStatus(
    profileId: string,
    patch: Partial<IpadPrinterWorkerStatus>,
  ): void {
    this.profileStatuses.update((current) => ({
      ...current,
      [profileId]: { ...(current[profileId] || EMPTY_STATUS), ...patch },
    }));
    this.refreshAggregateStatus();
  }

  private refreshAggregateStatus(): void {
    const statuses = Object.values(this.profileStatuses());
    const lastHeartbeatAt =
      statuses
        .map((item) => item.lastHeartbeatAt)
        .filter((item): item is string => Boolean(item))
        .sort()
        .at(-1) || null;
    const lastPrintedJobId =
      statuses
        .map((item) => item.lastPrintedJobId)
        .filter((item): item is number => item !== null)
        .sort((a, b) => b - a)[0] ?? null;
    this.status.set({
      running: statuses.some((item) => item.running),
      configured: statuses.length > 0 && statuses.every((item) => item.configured),
      nativePrinterAvailable: this.printer.isNativeAvailable,
      connected: statuses.length > 0 && statuses.every((item) => item.connected),
      lastHeartbeatAt,
      lastPrintedJobId,
      lastError: statuses.find((item) => item.lastError)?.lastError || null,
    });
  }
}

function normalizeProfile(profile: TabletPrinterProfile): TabletPrinterProfile {
  return {
    id: profile.id.trim(),
    name: profile.name.trim(),
    token: profile.token.trim(),
    deviceId: profile.deviceId.trim().toUpperCase(),
    deviceName: profile.deviceName.trim(),
  };
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}
