/**
 * Service handling the independent verification addresses (IVAs).
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient, httpResource, HttpResourceRef } from '@angular/common/http';
import { computed, inject, Service, signal, untracked } from '@angular/core';
import { AuthService } from '@app/auth/services/auth';
import { ConfigService } from '@app/shared/services/config';
import {
  CacheBucket,
  HttpCacheManager,
  volatileCacheContext,
} from '@app/shared/utils/http-cache';
import { map, Observable, tap, throwError } from 'rxjs';
import { Iva, IvaFilter, IvaState, IvaType, UserWithIva } from '../models/iva';

/**
 * IVA service
 */
@Service()
export class IvaService {
  #http = inject(HttpClient);
  #httpCache = inject(HttpCacheManager);

  // All lists of IVAs share one bucket, since a change to an IVA affects both the
  // list of its user and the list of all users.
  #ivasBucket = new CacheBucket();
  #ivasContext = volatileCacheContext(this.#ivasBucket);

  #config = inject(ConfigService);
  #authUrl = this.#config.authUrl;
  #usersUrl = `${this.#authUrl}/users`;

  #auth = inject(AuthService);

  #userIvasUrl = (userId: string) => `${this.#usersUrl}/${userId}/ivas`;

  // signal to load a single user's IVAs
  #userId = signal<string | undefined>(undefined);

  /**
   * Load a given user's IVAs.
   * When these are the IVAs that were loaded last, they are requested again, so that
   * opening a page again shows changes once the cached response has expired.
   * @param userId - the user ID to load the IVAs for (default: current user)
   */
  loadUserIvas(userId: string | undefined = undefined): void {
    if (!userId) {
      userId = this.#auth.user()?.id;
      if (!userId) return;
    }
    // this method is called in effects, which must not depend on the last user
    if (untracked(this.#userId) === userId) {
      this.userIvas.reload();
    } else {
      this.#userId.set(userId);
    }
  }

  /**
   * Reload a given user's IVAs, bypassing the HTTP cache
   * @param userId - the user ID to load the IVAs for (default: current user)
   */
  reloadUserIvas(userId: string | undefined = undefined): void {
    this.#httpCache.delete(this.#ivasBucket);
    this.loadUserIvas(userId);
  }

  /**
   * Resource for loading an array with the IVAs of the selected user
   */
  userIvas = httpResource<Iva[]>(
    () => {
      const userId = this.#userId();
      if (!userId) return undefined;
      return { url: this.#userIvasUrl(userId), context: this.#ivasContext };
    },
    {
      defaultValue: [],
    },
  );

  #ivasUrl = `${this.#authUrl}/ivas`;

  #allIvasFilter = signal<IvaFilter | undefined>(undefined);

  // signal to load all users' IVAs
  #loadAll = signal<boolean>(false);

  /**
   * Load all users' IVAs
   */
  loadAllIvas(): void {
    this.#loadAll.set(true);
  }

  /**
   * Reload all users' IVAs, bypassing the HTTP cache.
   * When the IVAs have not been requested yet in this session, this starts the
   * first load, since reloading an idle resource would do nothing.
   */
  reloadAllIvas(): void {
    this.#httpCache.delete(this.#ivasBucket);
    if (this.#loadAll()) {
      this.allIvas.reload();
    } else {
      this.loadAllIvas();
    }
  }

  /**
   * The current filter for the list of all IVAs
   */
  allIvasFilter = computed(
    () =>
      this.#allIvasFilter() ?? {
        name: '',
        fromDate: undefined,
        toDate: undefined,
        state: undefined,
      },
  );

  /**
   * Set a filter for the list of all IVAs
   * @param filter - the filter to apply
   */
  setAllIvasFilter(filter: IvaFilter): void {
    this.#allIvasFilter.set(filter);
  }

  /**
   * Resource for loading all IVAs
   */
  allIvas = httpResource<UserWithIva[]>(
    () =>
      this.#loadAll() ? { url: this.#ivasUrl, context: this.#ivasContext } : undefined,
    {
      defaultValue: [],
    },
  );

  /**
   * Check for ambiguous users in the list of all IVAs
   * (users with same name and email but different user ID).
   * This should normally not happen, but want if it does.
   * In that case, the LS ID should be checked for disambiguation.
   */
  ambiguousUserIds = computed(() => {
    const ambiguousUserIds = new Set<string>();
    const allIvas = this.allIvas;
    if (!allIvas.isLoading() && !allIvas.error()) {
      const ivas = allIvas.value();
      const userNameAndEmailMap = new Map<string, string>();
      for (const { user_id, user_name, user_email } of ivas) {
        const userNameAndEmail = `${user_name} <${user_email}>`;
        const userId = userNameAndEmailMap.get(userNameAndEmail);
        if (userId) {
          if (userId != user_id) {
            ambiguousUserIds.add(userId);
            ambiguousUserIds.add(user_id);
          }
        } else {
          userNameAndEmailMap.set(userNameAndEmail, user_id);
        }
      }
    }
    return ambiguousUserIds;
  });

  /**
   * Signal that gets all IVAs filtered by the current filter
   */
  allIvasFiltered = computed(() => {
    if (this.allIvas.error()) return [];
    let ivas = this.allIvas.value();
    const filter = this.#allIvasFilter();
    if (ivas.length && filter) {
      const name = filter.name.trim().toLowerCase();
      if (name) {
        ivas = ivas.filter(
          (iva) =>
            iva.user_name.toLowerCase().includes(name) ||
            iva.user_email.toLowerCase().includes(name),
        );
      }
      if (filter.fromDate) {
        const fromDate = filter.fromDate.toISOString();
        ivas = ivas.filter((iva) => iva.changed >= fromDate);
      }
      if (filter.toDate) {
        const toDate = filter.toDate.toISOString();
        ivas = ivas.filter((iva) => iva.changed <= toDate);
      }
      if (filter.state) {
        ivas = ivas.filter((iva) => iva.state === filter.state);
      }
    }
    return ivas;
  });

  /**
   * Apply a change to a loaded list of IVAs, so that no reload is required.
   * While the list is loading, the request is started again instead: its response may
   * lack the change, and setting a value would abort it and leave an incomplete list.
   * @param resource - the resource holding the list
   * @param update - the function that applies the change to the list
   */
  #updateListLocally<T extends Iva>(
    resource: HttpResourceRef<T[]>,
    update: (ivas: T[]) => T[],
  ): void {
    if (resource.isLoading()) {
      // a resource ignores a reload while it is loading, so abort the request first
      resource.value.set(resource.hasValue() ? resource.value() : []);
      resource.reload();
    } else if (!resource.error()) {
      resource.value.set(update(resource.value()));
    }
  }

  /**
   * Add an IVA locally
   * The user name is added properly if added for the current user
   * (the UI does not allow adding IVAs for other users anyway).
   * @param opts - the options for adding the IVA
   * @param opts.id - the IVA ID
   * @param opts.type  - the IVA type
   * @param opts.value  - the IVA value
   * @param opts.userId - the user ID to crate the IVAs for
   */
  #addIvaLocally({
    id,
    type,
    value,
    userId,
  }: {
    id: string;
    type: IvaType;
    value: string;
    userId?: string;
  }): void {
    this.#httpCache.delete(this.#ivasBucket);
    const iva: Iva = {
      id,
      type,
      value,
      state: IvaState.Unverified,
      changed: new Date().toISOString(),
    };
    this.#updateListLocally(this.userIvas, (ivas) => [...ivas, iva]);
    const user = this.#auth.user();
    const userWithIva: UserWithIva = {
      ...iva,
      user_id: userId ?? user?.id ?? '',
      user_name: user?.name ?? '',
      user_email: user?.email ?? '',
    };
    this.#updateListLocally(this.allIvas, (ivas) => [...ivas, userWithIva]);
  }

  /**
   * Create an IVA for the given user
   * @param opts - the options for creating the IVA
   * @param opts.type  - the IVA type
   * @param opts.value  - the IVA value
   * @param opts.userId - the user ID to crate the IVAs for (default: current user)
   * @returns the IVA ID as an observable if successful
   */
  createIva({
    type,
    value,
    userId,
  }: {
    type: IvaType;
    value: string;
    userId?: string;
  }): Observable<string> {
    if (!type || !value) {
      return throwError(() => new Error('IVA type or value missing'));
    }
    if (!userId) {
      userId = this.#auth.user()?.id;
      if (!userId) return throwError(() => new Error('Not authenticated'));
    }
    return this.#http
      .post<{ id: string }>(this.#userIvasUrl(userId), { type, value })
      .pipe(
        map(({ id }) => id),
        tap((id) => this.#addIvaLocally({ id, type, value, userId })),
      );
  }

  /**
   * Delete an IVA locally
   * @param ivaId - the ID of the IVA to delete
   */
  #deleteIvaLocally(ivaId: string): void {
    this.#httpCache.delete(this.#ivasBucket);
    const update = <T extends { id: string }>(ivas: T[]): T[] =>
      ivas.filter((iva) => iva.id !== ivaId);
    this.#updateListLocally(this.userIvas, update);
    this.#updateListLocally(this.allIvas, update);
  }

  /**
   * Delete an IVA of the given user
   * and also remove it locally, so that no reload is required.
   * @param opts - the options for deleting the IVA
   * @param opts.ivaId - the IVA ID to delete
   * @param opts.userId - the user ID to crate the IVAs for (default: current user)
   * @returns a null value as an observable if successful
   */
  deleteIva({ ivaId, userId }: { ivaId: string; userId?: string }): Observable<null> {
    if (!ivaId) {
      return throwError(() => new Error('IVA ID missing'));
    }
    if (!userId) {
      userId = this.#auth.user()?.id;
      if (!userId) return throwError(() => new Error('Not authenticated'));
    }
    return this.#http
      .delete<null>(`${this.#userIvasUrl(userId)}/${ivaId}`)
      .pipe(tap(() => this.#deleteIvaLocally(ivaId)));
  }

  #ivasRpcUrl = (ivaId: string) => `${this.#authUrl}/rpc/ivas/${ivaId}`;

  /**
   * Update the state of all IVAs locally
   * @param ivaId - the ID of the IVA to update
   * @param state - the new state of the IVA
   */
  #updateIvaStateLocally(ivaId: string, state: IvaState): void {
    this.#httpCache.delete(this.#ivasBucket);
    const update = <T extends { id: string }>(ivas: T[]): T[] =>
      ivas.map((iva) => (iva.id === ivaId ? { ...iva, state } : iva));
    this.#updateListLocally(this.userIvas, update);
    this.#updateListLocally(this.allIvas, update);
  }

  /**
   * Unverify an IVA of the current user
   * and update the IVA state locally if successful.
   * @param ivaId - the ID of the IVA
   * @returns null as an observable if successful
   */
  unverifyIva(ivaId: string): Observable<null> {
    return this.#http
      .post<null>(`${this.#ivasRpcUrl(ivaId)}/unverify`, null)
      .pipe(tap(() => this.#updateIvaStateLocally(ivaId, IvaState.Unverified)));
  }

  /**
   * Request the verification of an IVA of the current user
   * and update the IVA state locally if successful.
   * @param ivaId - the ID of the IVA
   * @param ivaType - the type of the IVA (needed to anticipate next state)
   * @returns null as an observable if successful
   */
  requestCodeForIva(ivaId: string, ivaType?: IvaType): Observable<null> {
    return this.#http
      .post<null>(`${this.#ivasRpcUrl(ivaId)}/request-code`, null)
      .pipe(
        tap(() =>
          this.#updateIvaStateLocally(
            ivaId,
            ivaType === IvaType.Phone
              ? IvaState.CodeTransmitted
              : IvaState.CodeRequested,
          ),
        ),
      );
  }

  /**
   * Create verification code for an IVA of the current user
   * and update the IVA state locally if successful.
   * @param ivaId - the ID of the IVA
   * @returns the verification code as an observable if successful
   */
  createCodeForIva(ivaId: string): Observable<string> {
    return this.#http
      .post<{
        verification_code: string;
      }>(`${this.#ivasRpcUrl(ivaId)}/create-code`, null)
      .pipe(
        map(({ verification_code }) => verification_code),
        tap(() => this.#updateIvaStateLocally(ivaId, IvaState.CodeCreated)),
      );
  }

  /**
   * Confirm verification code transmission for an IVA of the current user
   * and update the IVA state locally if successful.
   * @param ivaId - the ID of the IVA
   * @returns null as an observable if successful
   */
  confirmTransmissionForIva(ivaId: string): Observable<null> {
    return this.#http
      .post<null>(`${this.#ivasRpcUrl(ivaId)}/code-transmitted`, null)
      .pipe(tap(() => this.#updateIvaStateLocally(ivaId, IvaState.CodeTransmitted)));
  }

  /**
   * Validate verification code for an IVA of the current user
   * and update the IVA state locally if successful or too many attempts.
   * @param ivaId - the ID of the IVA
   * @param code - the verification code to be validated
   * @returns null as an observable if successfully validated,
   * if invalid, yields an error with status code 403 (Forbidden)
   * if too many attempts, yields an error with status code 429 (Too Many Requests).
   */
  validateCodeForIva(ivaId: string, code: string): Observable<null> {
    return this.#http
      .post<null>(`${this.#ivasRpcUrl(ivaId)}/validate-code`, {
        verification_code: code,
      })
      .pipe(
        tap({
          next: () => this.#updateIvaStateLocally(ivaId, IvaState.Verified),
          error: (err) => {
            if (err.status === 429) {
              this.#updateIvaStateLocally(ivaId, IvaState.Unverified);
            }
          },
        }),
      );
  }
}
