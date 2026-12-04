/**
 * A help button that explains a form field in a popover
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import {
  CdkConnectedOverlay,
  CdkOverlayOrigin,
  ConnectedPosition,
} from '@angular/cdk/overlay';
import {
  Component,
  computed,
  ElementRef,
  input,
  signal,
  viewChild,
} from '@angular/core';

/** A paragraph of the help text, or a list of its items */
export type HelpBlock = { paragraph: string } | { items: string[] };

/** The number of field help popovers so far, to give each a unique ID */
let helpCount = 0;

/**
 * Group the lines of a help text into paragraphs and lists.
 * Lines starting with "- " are list items, all other lines are paragraphs.
 * @param lines - the lines of the help text
 * @returns the paragraphs and lists in their order
 */
export function helpBlocks(lines: readonly string[]): HelpBlock[] {
  const blocks: HelpBlock[] = [];
  for (const line of lines) {
    if (line.startsWith('- ')) {
      const last = blocks.at(-1);
      if (last && 'items' in last) last.items.push(line.slice(2));
      else blocks.push({ items: [line.slice(2)] });
    } else {
      blocks.push({ paragraph: line });
    }
  }
  return blocks;
}

/**
 * A "?" button next to a form field that shows what the field is about.
 * A click or Enter opens and closes the help, and Escape or a click elsewhere closes it.
 */
@Component({
  selector: 'app-field-help',
  imports: [CdkConnectedOverlay, CdkOverlayOrigin],
  templateUrl: './field-help.html',
  host: { class: 'inline-flex' },
})
export class FieldHelp {
  /** The label of the field, to name the button */
  label = input.required<string>();

  /** The lines of the help text; lines starting with "- " become a list */
  text = input.required<readonly string[]>();

  protected blocks = computed(() => helpBlocks(this.text()));

  protected isOpen = signal(false);

  protected readonly popoverId = `field-help-${++helpCount}`;

  /** Below the button, or above it where there is no room below */
  protected readonly positions: ConnectedPosition[] = [
    {
      originX: 'start',
      originY: 'bottom',
      overlayX: 'start',
      overlayY: 'top',
      offsetY: 4,
    },
    { originX: 'end', originY: 'bottom', overlayX: 'end', overlayY: 'top', offsetY: 4 },
    {
      originX: 'start',
      originY: 'top',
      overlayX: 'start',
      overlayY: 'bottom',
      offsetY: -4,
    },
    {
      originX: 'end',
      originY: 'top',
      overlayX: 'end',
      overlayY: 'bottom',
      offsetY: -4,
    },
  ];

  private button = viewChild.required<ElementRef<HTMLButtonElement>>('button');

  /**
   * Open or close the help
   * @param event - the click on the button
   */
  protected toggle(event: Event): void {
    // a click on the button of a form field would also focus or open its control
    event.stopPropagation();
    this.isOpen.update((open) => !open);
  }

  /**
   * Close the help after a click outside of it, unless the click was on the button,
   * which toggles the help itself
   * @param event - the click outside of the popover
   */
  protected clickedOutside(event: MouseEvent): void {
    if (!this.button().nativeElement.contains(event.target as Node)) {
      this.isOpen.set(false);
    }
  }

  /**
   * Close the help on Escape and return the focus to the button
   * @param event - the key pressed while the help is open
   */
  protected keyPressed(event: KeyboardEvent): void {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    this.isOpen.set(false);
    this.button().nativeElement.focus();
  }
}
