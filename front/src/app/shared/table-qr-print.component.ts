import { Component, ElementRef, inject, signal, viewChild } from '@angular/core';
import type { Table } from '../services/api.service';
import { IpadPrinterWorkerService } from '../services/ipad-printer-worker.service';
import { tableMenuUrl } from './host-portal.util';

@Component({
  selector: 'app-table-qr-print',
  template: `
    <dialog #picker aria-labelledby="qr-print-heading" (cancel)="cancel()">
      <h3 id="qr-print-heading">Print QR · {{ label()?.name }}</h3>
      @for (printer of worker.labelPrinters(); track printer.id) {
        <button type="button" [disabled]="!printer.ready || busy()" (click)="send(printer.id)">
          <strong>{{ printer.name }}</strong>
          <span>{{ printer.deviceName }}{{ printer.ready ? '' : ' · Offline' }}</span>
        </button>
      }
      <button type="button" class="cancel" (click)="cancel()">Cancel</button>
    </dialog>
    @if (message()) {
      <div class="qr-status" role="status" [class.failed]="failed()">{{ message() }}</div>
    }
  `,
  styles: [`
    dialog { margin: auto; width: min(90vw, 360px); border: none; border-radius: 18px; padding: 20px; }
    dialog::backdrop { background: #17212e80; }
    h3 { margin: 0 0 16px; }
    button { display: grid; gap: 4px; padding: 13px; width: 100%; border: 1px solid #ddd;
      border-radius: 12px; background: white; text-align: left; font: inherit; margin-top: 8px; }
    button:disabled { opacity: .55; }
    span { font-size: .85rem; color: #525d66; }
    .cancel { background: #f3f4f6; text-align: center; }
    .qr-status { position: fixed; z-index: 100000; bottom: 24px; left: 50%; transform: translateX(-50%);
      padding: 14px 20px; width: max-content; max-width: 90vw; border-radius: 14px; background: #163e37;
      color: white; font-weight: 600; pointer-events: none; }
    .failed { background: #8d321f; }
  `],
})
export class TableQrPrintComponent {
  readonly native = typeof window !== 'undefined' && !!window.Capacitor?.isNativePlatform?.();
  readonly worker = inject(IpadPrinterWorkerService);
  readonly busy = signal(false);
  readonly message = signal('');
  readonly failed = signal(false);
  readonly label = signal<{ name: string; url: string } | null>(null);
  private readonly picker = viewChild.required<ElementRef<HTMLDialogElement>>('picker');
  private timer?: ReturnType<typeof setTimeout>;

  open(table: Table): void {
    if (this.busy() || this.label()) return;
    if (!table.token || !table.qr_access || !table.name.trim()) {
      this.notify('Missing table QR. Refresh the tables and try again.', true);
      return;
    }
    const printers = this.worker.labelPrinters();
    if (!printers.some(p => p.ready)) {
      this.notify('No printer ready. Connect a printer in Settings → Printing.', true);
      return;
    }
    this.label.set({ name: table.name.trim(), url: tableMenuUrl(table) });
    if (printers.length === 1) void this.send(printers[0].id);
    else this.picker().nativeElement.showModal();
  }

  cancel(): void {
    this.picker().nativeElement.close();
    this.label.set(null);
  }

  async send(id: string): Promise<void> {
    const label = this.label();
    const printer = this.worker.labelPrinters().find(p => p.id === id && p.ready);
    if (!label || !printer || this.busy()) return;
    this.busy.set(true);
    this.cancel();
    this.notify(`Printing ${label.name}…`);
    try {
      const { renderTableQrLabel } = await import('../services/morinaga-receipt');
      await this.worker.printLabel(id, await renderTableQrLabel(label.name, label.url));
      this.notify(`${label.name} QR sent to ${printer.name}.`);
    } catch {
      this.notify(`Check ${printer.name} for the ${label.name} label before retrying.`, true);
    } finally {
      this.busy.set(false);
    }
  }

  private notify(message: string, failed = false): void {
    clearTimeout(this.timer);
    this.failed.set(failed);
    this.message.set(message);
    this.timer = setTimeout(() => this.message.set(''), failed ? 5500 : 2800);
  }
}
