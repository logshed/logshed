import { fireEvent, within } from '@testing-library/react';

/** Opens the log drawer's Create Rule from Log menu and picks the option whose name starts with label. */
export function chooseCreateRule(label: string, container: HTMLElement = document.body): void {
  fireEvent.click(within(container).getByRole('button', { name: /Create Rule from Log/i }));
  fireEvent.click(within(container).getByRole('menuitem', { name: new RegExp(`^${label}`) }));
}
