import { inject } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { getRuntimePortalMode, getRuntimeTenantId } from '../shared/runtime-config.util';
import { isNativeShell } from '../shared/native-shell.util';
import { ApiService } from '../services/api.service';
import { map } from 'rxjs';

/** Route a dedicated deployment directly into its configured restaurant portal. */
export const portalRootGuard: CanActivateFn = () => {
  const router = inject(Router);
  const mode = getRuntimePortalMode();
  const tenantId = getRuntimeTenantId();

  if (mode === 'customer' && tenantId) {
    return router.createUrlTree(['/public-menu', tenantId]);
  }
  if (mode === 'staff') {
    const login = router.createUrlTree(['/login'], {
      queryParams: tenantId ? { tenant: tenantId } : undefined,
    });
    if (!tenantId || !isNativeShell()) return login;
    const api = inject(ApiService);
    return api.waitForInitialAuthCheck().pipe(
      map(() => api.getCurrentUser()),
      map(user => user?.tenant_id === tenantId && !user.provider_id && user.role !== 'courier'
        ? router.createUrlTree(['/dashboard']) : login),
    );
  }
  if (mode === 'management') {
    return router.createUrlTree(['/management/login'], {
      queryParams: tenantId ? { tenant: tenantId } : undefined,
    });
  }
  return true;
};
