/**
 * Test the help button of form fields
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { render, screen, waitFor } from '@testing-library/angular';
import userEvent from '@testing-library/user-event';
import { FieldHelp, helpBlocks } from './field-help';

const TEXT = [
  'What to enter here.',
  'Include:',
  '- the first thing',
  '- the second thing',
  'That is all.',
];

describe('helpBlocks', () => {
  it('groups lines starting with a dash into lists', () => {
    expect(helpBlocks(TEXT)).toEqual([
      { paragraph: 'What to enter here.' },
      { paragraph: 'Include:' },
      { items: ['the first thing', 'the second thing'] },
      { paragraph: 'That is all.' },
    ]);
  });
});

describe('FieldHelp', () => {
  /**
   * Render the help button for a field
   * @returns the button
   */
  async function setup() {
    await render(FieldHelp, { inputs: { label: 'Postcode', text: TEXT } });
    return screen.getByRole('button', { name: 'About this field: Postcode' });
  }

  it('opens and closes the help with the button', async () => {
    const button = await setup();
    expect(screen.queryByRole('note')).toBeNull();

    await userEvent.click(button);
    const note = screen.getByRole('note');
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(button).toHaveAttribute('aria-controls', note.id);
    expect(note).toHaveTextContent('What to enter here.');
    expect(screen.getAllByRole('listitem')).toHaveLength(2);

    await userEvent.click(button);
    await waitFor(() => expect(screen.queryByRole('note')).toBeNull());
    expect(button).toHaveAttribute('aria-expanded', 'false');
  });

  it('closes the help on Escape and returns the focus to the button', async () => {
    const button = await setup();
    button.focus();
    await userEvent.keyboard('{Enter}');
    expect(screen.getByRole('note')).toBeVisible();

    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('note')).toBeNull());
    expect(button).toHaveFocus();
  });

  it('closes the help on a click elsewhere', async () => {
    const button = await setup();
    await userEvent.click(button);
    expect(screen.getByRole('note')).toBeVisible();

    await userEvent.click(document.body);
    await waitFor(() => expect(screen.queryByRole('note')).toBeNull());
  });
});
