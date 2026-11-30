import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Dialog } from '../components/Dialog';

function Harness({ onClose }: { onClose?: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button type="button" onClick={() => setOpen(true)}>Open dialog</button>
      <button type="button">Outside</button>
      <Dialog
        open={open}
        title="Confirm action"
        onClose={() => { onClose?.(); setOpen(false); }}
        footer={<><button type="button" data-autofocus>Cancel</button><button type="button">Confirm</button></>}
      >
        <label>Reason <input type="text" /></label>
      </Dialog>
    </div>
  );
}

describe('dialog keyboard behaviour (h)', () => {
  it('moves focus in, traps Tab and Shift+Tab, closes on Escape and restores focus', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<Harness onClose={onClose} />);
    const opener = screen.getByRole('button', { name: 'Open dialog' });
    opener.focus();
    await user.keyboard('{Enter}');

    const dialog = await screen.findByRole('dialog', { name: 'Confirm action' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    const cancel = screen.getByRole('button', { name: 'Cancel' });
    const confirm = screen.getByRole('button', { name: 'Confirm' });
    const close = screen.getByRole('button', { name: /close confirm action/i });
    const input = screen.getByLabelText('Reason');
    expect(cancel).toHaveFocus(); // the safe choice gets initial focus

    // forward: Cancel -> Confirm -> wraps to Close -> input -> Cancel; focus never leaves the dialog
    await user.tab();
    expect(confirm).toHaveFocus();
    await user.tab();
    expect(close).toHaveFocus();
    await user.tab();
    expect(input).toHaveFocus();
    await user.tab();
    expect(cancel).toHaveFocus();

    // backward from the first focusable wraps to the last
    close.focus();
    await user.tab({ shift: true });
    expect(confirm).toHaveFocus();
    for (let i = 0; i < 6; i += 1) {
      await user.tab();
      expect(dialog).toContainElement(document.activeElement as HTMLElement);
    }
    expect(screen.getByRole('button', { name: 'Outside' })).not.toHaveFocus();

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('closes from the Close button and from a backdrop press, but not from a press inside', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<Harness onClose={onClose} />);
    await user.click(screen.getByRole('button', { name: 'Open dialog' }));
    await user.click(screen.getByLabelText('Reason'));
    expect(onClose).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: /close confirm action/i }));
    expect(onClose).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Open dialog' }));
    const backdrop = (await screen.findByRole('dialog')).parentElement!;
    await user.pointer({ keys: '[MouseLeft]', target: backdrop });
    expect(onClose).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
