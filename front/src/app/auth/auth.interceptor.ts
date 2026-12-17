import { HttpInterceptorFn, HttpErrorResponse } from '@angular/common/http';
import { inject, Injector } from '@angular/core';
import { Router } from '@angular/router';
import { catchError, throwError, switchMap } from 'rxjs';
import { ApiService } from '../services/api.service';
import { isCustomerPublicHost } from '../shared/host-portal.util';

/** Routes that do not require auth; never redirect to login on 401 when on these. */
function isPublicRoute(url: string): boolean {
  const path = (url || '').split('?')[0].replace(/\/$/, '') || '/';
  return (
    path === '/' ||
    path === '/login' ||
    path === '/register' ||
    (path === '/orders' && isCustomerPublicHost()) ||
    path === '/courier/login' ||
    path.startsWith('/provider/login') ||
    path.startsWith('/provider/register') ||
    path.startsWith('/provider/forgot-password') ||
    path.startsWith('/menu/') ||
    path.startsWith('/book/') ||
    path.startsWith('/waitlist/') ||
    path.startsWith('/feedback/') ||
    path === '/reservation'
  );
}

/** Login path for the current portal (staff vs courier vs provider). */
function loginPathForCurrentRoute(routerUrl: string): string {
  const path = getCurrentPath(routerUrl);
  if (path.startsWith('/courier')) return '/courier/login';
  if (path.startsWith('/provider')) return '/provider/login';
  return '/login';
}

/** Current browser path (used when router.url not yet updated, e.g. on initial load). */
function getCurrentPath(routerUrl: string): string {
  if (routerUrl && routerUrl.length > 0) return routerUrl;
  if (typeof window !== 'undefined' && window.location?.pathname) {
    return window.location.pathname;
  }
  return '';
}

export const authInterceptor: HttpInterceptorFn = (req, next) => {
  // Printer agents authenticate independently, including before staff login.
  // Never send staff cookies or refresh/log out staff for a rejected device token.
  if (req.headers.has('X-Printer-Agent-Token')) {
    return next(req.clone({ withCredentials: false, credentials: 'omit' }));
  }

  // Do not inject ApiService here: HttpClient creation runs interceptors while ApiService is still
  // constructing (NG0200). Resolve ApiService lazily inside error handling via Injector.
  const injector = inject(Injector);
  const router = inject(Router);

  const sendCredentials = !isCustomerPublicHost();

  // On the public customer host, never attach staff auth cookies.
  req = req.clone({
    withCredentials: sendCredentials
  });

  return next(req).pipe(
    catchError((error: HttpErrorResponse) => {
      const apiService = injector.get(ApiService);
      // Handle 401 Unauthorized errors
      if (error.status === 401) {
        // On public routes, do not redirect or refresh; let the request fail
        const currentPath = getCurrentPath(router.url);
        if (isPublicRoute(currentPath)) {
          return throwError(() => error);
        }

        // CheckAuth (GET /users/me) failing is expected when not logged in; do not redirect or refresh.
        // Let the route guard or component handle it (e.g. authGuard redirects for protected routes).
        if (req.url.includes('/users/me')) {
          return throwError(() => error);
        }

        // The guard or the original request owns recovery. Never recurse on logout
        // or treat a failed retry of the business operation as a failed refresh.
        if (req.url.includes('/refresh') || req.url.includes('/token') || req.url.includes('/logout')) {
          return throwError(() => error);
        }

        return apiService.refreshToken().pipe(
          catchError((refreshError: HttpErrorResponse) => {
            if (refreshError.status === 401) {
              const loginPath = loginPathForCurrentRoute(router.url);
              if (!router.url.startsWith(loginPath)) {
                void router.navigate([loginPath]);
              }
            }
            return throwError(() => refreshError);
          }),
          switchMap(() => next(req)),
        );
      }
      return throwError(() => error);
    })
  );
};
