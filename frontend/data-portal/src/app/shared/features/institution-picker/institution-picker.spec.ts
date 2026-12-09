/**
 * Test the institution picker
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { inputBinding, outputBinding, signal, twoWayBinding } from '@angular/core';
import { Institution, RorOrganization } from '@app/shared/models/ror';
import { RorService } from '@app/shared/services/ror';
import { render, screen } from '@testing-library/angular';
import userEvent from '@testing-library/user-event';
import { Observable, of, throwError } from 'rxjs';
import { InstitutionPicker } from './institution-picker';

const DKFZ: RorOrganization = {
  id: 'https://ror.org/04cdgtt98',
  name: 'German Cancer Research Center',
  alias: 'Deutsches Krebsforschungszentrum',
  city: 'Heidelberg',
  country: 'DE',
  countryName: 'Germany',
};

describe('InstitutionPicker', () => {
  const search = vitest.fn<(query: string) => Observable<RorOrganization[]>>();
  const picked = vitest.fn();
  const value = signal<Institution>({ name: '', ror_id: null });

  /**
   * Render the picker with a fresh value
   * @param note - a note to follow the hint below the field
   * @returns the rendered picker
   */
  async function setup(note = '') {
    value.set({ name: '', ror_id: null });
    picked.mockReset();
    return render(InstitutionPicker, {
      bindings: [
        twoWayBinding('value', value),
        outputBinding('picked', picked),
        inputBinding('note', () => note),
      ],
      providers: [{ provide: RorService, useValue: { search } }],
    });
  }

  beforeEach(() => search.mockReset());

  it('suggests institutions from ROR and takes the picked one', async () => {
    search.mockReturnValue(of([DKFZ]));
    await setup();
    const user = userEvent.setup();

    await user.type(screen.getByRole('combobox', { name: 'Institution' }), 'Krebs');
    const option = await screen.findByRole('option', {
      name: /German Cancer Research Center/,
    });
    expect(option).toHaveTextContent(
      'Also called Deutsches Krebsforschungszentrum. Heidelberg, Germany',
    );
    expect(search).toHaveBeenCalledTimes(1);
    expect(search).toHaveBeenCalledWith('Krebs');

    await user.click(option);

    expect(value()).toEqual({ name: DKFZ.name, ror_id: DKFZ.id });
    expect(picked).toHaveBeenCalledWith(DKFZ);
    expect(screen.queryByText('Start typing, then pick from the list.')).toBeNull();
    expect(
      screen.getByRole('link', { name: 'Open the record (new tab)' }),
    ).toHaveAttribute('href', DKFZ.id);
  });

  it('keeps a note after the hint, also once an institution is picked', async () => {
    search.mockReturnValue(of([DKFZ]));
    await setup('Published.');
    const user = userEvent.setup();

    expect(
      screen.getByText('Start typing, then pick from the list. Published.'),
    ).toBeVisible();

    await user.type(screen.getByRole('combobox'), 'Krebs');
    await user.click(await screen.findByRole('option', { name: /German Cancer/ }));

    expect(
      screen.getByText(/to check it's your institution\. Published\./),
    ).toBeVisible();
  });

  it('takes the name as typed if it is not in ROR', async () => {
    search.mockReturnValue(of([]));
    await setup();
    const user = userEvent.setup();

    await user.type(screen.getByRole('combobox'), 'Lab Example');
    await user.click(
      await screen.findByRole('option', {
        name: 'No match in ROR. Use "Lab Example" as typed',
      }),
    );

    expect(value()).toEqual({ name: 'Lab Example', ror_id: null });
    expect(picked).not.toHaveBeenCalled();
  });

  it('unlinks the institution when its name is edited', async () => {
    search.mockReturnValue(of([DKFZ]));
    await setup();
    const user = userEvent.setup();
    const input = screen.getByRole('combobox');

    await user.type(input, 'Krebs');
    await user.click(await screen.findByRole('option', { name: /German Cancer/ }));
    await user.type(input, 'x');

    expect(value()).toEqual({ name: `${DKFZ.name}x`, ror_id: null });
  });

  it('works as a text field while ROR cannot be reached', async () => {
    search.mockReturnValue(throwError(() => new Error('offline')));
    await setup();
    const user = userEvent.setup();

    await user.type(screen.getByRole('combobox'), 'Lab');
    expect(
      await screen.findByText(
        /The list of institutions can't be loaded\. Make sure that a browser extension/,
      ),
    ).toBeVisible();
    expect(screen.queryByRole('option')).toBeNull();

    await user.type(screen.getByRole('combobox'), ' Example');
    expect(value()).toEqual({ name: 'Lab Example', ror_id: null });
  });

  it('asks ROR again after it could not be reached', async () => {
    search.mockReturnValueOnce(throwError(() => new Error('offline')));
    search.mockReturnValue(of([DKFZ]));
    await setup();
    const user = userEvent.setup();

    await user.type(screen.getByRole('combobox'), 'Krebs');
    expect(
      await screen.findByText(
        /The list of institutions can't be loaded\. Make sure that a browser extension/,
      ),
    ).toBeVisible();

    await user.type(screen.getByRole('combobox'), 'f');
    expect(await screen.findByRole('option', { name: /German Cancer/ })).toBeVisible();
    expect(search).toHaveBeenCalledTimes(2);
  });
});
