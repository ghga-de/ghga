/**
 * Form control for choosing an institution from ROR, or entering it as free text
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import {
  Component,
  computed,
  ElementRef,
  inject,
  input,
  model,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { toObservable, toSignal } from '@angular/core/rxjs-interop';
import { FormValueControl, ValidationError } from '@angular/forms/signals';
import {
  MatAutocompleteModule,
  MatAutocompleteSelectedEvent,
} from '@angular/material/autocomplete';
import { ErrorStateMatcher } from '@angular/material/core';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { catchError, debounceTime, map, Observable, of, switchMap } from 'rxjs';
import { Institution, RorOrganization } from '../../models/ror';
import { cleanRorQuery, MIN_ROR_QUERY_LENGTH, RorService } from '../../services/ror';
import { ExternalLink } from '../../ui/external-link/external-link';
import { FieldHelp } from '../../ui/field-help/field-help';

/** Wait this long after the last key stroke before asking ROR */
const DEBOUNCE_MS = 250;

/** The answer of ROR to a query; `undefined` while there is none */
type Suggestions = RorOrganization[] | 'unreachable' | undefined;

/**
 * Lets the user pick an institution suggested by the Research Organization Registry (ROR).
 * An institution that ROR does not list can be used as typed, without a ROR ID.
 * While ROR cannot be reached, the field works as a plain text field; the next
 * key stroke asks ROR again.
 */
@Component({
  selector: 'app-institution-picker',
  host: { class: 'block' },
  imports: [
    ExternalLink,
    FieldHelp,
    MatAutocompleteModule,
    MatFormFieldModule,
    MatInputModule,
  ],
  templateUrl: './institution-picker.html',
})
export class InstitutionPicker implements FormValueControl<Institution> {
  #ror = inject(RorService);

  /** The chosen institution (required by FormValueControl) */
  value = model.required<Institution>();

  /** The label of the field */
  label = input('Institution');

  /** A help text for the field, shown behind a "?" button; lines starting with "- " become a list */
  help = input<readonly string[]>();

  /** A note that follows the hint below the field, such as what happens to the answer */
  note = input('');

  /** Validation errors from the parent form */
  errors = input<readonly ValidationError.WithOptionalFieldTree[]>([]);

  /** Invalid state from the parent form */
  invalid = input(false);

  /** Touched state from the parent form */
  touched = input(false);

  /** Required state from the parent form */
  required = input(false);

  /** Emitted when the field loses the focus */
  touch = output<void>();

  /** Emitted when an institution is picked from the ROR suggestions */
  picked = output<RorOrganization>();

  private input = viewChild.required<ElementRef<HTMLInputElement>>('input');

  /** The text typed into the field, which ROR is asked about */
  #query = signal('');

  #suggestions = toSignal(
    toObservable(this.#query).pipe(
      map(cleanRorQuery),
      debounceTime(DEBOUNCE_MS),
      switchMap((query) => this.#search(query)),
    ),
  );

  /** Whether ROR could not be reached for the last query */
  #unreachable = computed(() => this.#suggestions() === 'unreachable');

  /** The organizations suggested for the current query */
  protected organizations = computed(() => {
    const suggestions = this.#suggestions();
    return Array.isArray(suggestions) ? suggestions : [];
  });

  /** A second line for each suggestion, with another matching name and the location */
  protected details = computed(() =>
    this.organizations().map((org) =>
      [
        org.alias && `Also called ${org.alias}`,
        [org.city, org.countryName].filter(Boolean).join(', '),
      ]
        .filter(Boolean)
        .join('. '),
    ),
  );

  /** The name as typed, without surrounding white space */
  protected typedName = computed(() => this.value().name.trim());

  /** The text of the option that takes the name as typed, if it is offered */
  protected typedOption = computed(() => {
    const suggestions = this.#suggestions();
    const name = this.typedName();
    if (!Array.isArray(suggestions) || !name) return '';
    const prefix = suggestions.length ? 'Not in the list? ' : 'No match in ROR. ';
    return `${prefix}Use "${name}" as typed`;
  });

  /** The hint below the field when no error is shown, none once a suggestion is picked */
  protected hint = computed(() => {
    if (this.value().ror_id) return '';
    if (this.#unreachable()) {
      return (
        "The list of institutions can't be loaded. Make sure that a browser extension" +
        ' does not block api.ror.org, or type the full name instead.'
      );
    }
    if (this.touched() && this.typedName()) {
      return "Not linked to ROR. That's fine if it isn't listed.";
    }
    return 'Start typing, then pick from the list.';
  });

  /** The first error message from the parent form */
  protected errorMessage = computed(() => this.errors()[0]?.message ?? '');

  /** Shows errors once the field has been touched */
  protected errorStateMatcher: ErrorStateMatcher = {
    isErrorState: () => this.touched() && this.invalid(),
  };

  /** Shows the name of a suggestion, or the text as typed, in the field */
  protected displayWith = (option: RorOrganization | string | null): string =>
    typeof option === 'string' ? option : (option?.name ?? '');

  /**
   * Ask ROR for organizations matching the query
   * @param query - the cleaned query
   * @returns the suggestions, or 'unreachable' if ROR could not be reached
   */
  #search(query: string): Observable<Suggestions> {
    if (query.length < MIN_ROR_QUERY_LENGTH) return of(undefined);
    return this.#ror.search(query).pipe(catchError(() => of('unreachable' as const)));
  }

  /**
   * Take the typed text as the name, which unlinks the institution from ROR
   * @param event - the input event of the text field
   */
  protected onInput(event: Event): void {
    const name = (event.target as HTMLInputElement).value;
    this.value.set({ name, ror_id: null });
    this.#query.set(name);
  }

  /**
   * Take the picked suggestion, or the name as typed
   * @param event - the selection event of the autocomplete panel
   */
  protected onSelected(event: MatAutocompleteSelectedEvent): void {
    const option = event.option.value as RorOrganization | string;
    if (typeof option === 'string') {
      this.value.set({ name: option, ror_id: null });
      return;
    }
    this.value.set({ name: option.name, ror_id: option.id });
    this.picked.emit(option);
  }

  /**
   * Focus the text field (used by the parent form to point at an error)
   * @param options - the focus options
   */
  focus(options?: FocusOptions): void {
    this.input().nativeElement.focus(options);
  }
}
