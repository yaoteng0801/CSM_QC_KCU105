from PyQt5.QtWidgets import QPushButton


class ButtonLocker:
    """Reference-counted enable/disable guard for a group of action buttons."""

    def __init__(self, button_list):
        self.button_list = button_list
        if not all(isinstance(button, QPushButton) for button in button_list):
            raise ValueError("All items in button_list must be QPushButton instances.")
        self._button_lock_count = 0

    def _lock_action_buttons(self):
        self._button_lock_count += 1
        if self._button_lock_count == 1:
            self._set_action_buttons_enabled(False)

    def _unlock_action_buttons(self):
        if self._button_lock_count == 0:
            return
        self._button_lock_count -= 1
        if self._button_lock_count == 0:
            self._set_action_buttons_enabled(True)

    def _set_action_buttons_enabled(self, enabled):
        for button in self.button_list:
            button.setEnabled(enabled)

    def _run_locked_action(self, slot_function):
        if self._button_lock_count > 0:
            print("Another action is still running. Please wait.")
            return None
        self._lock_action_buttons()
        try:
            return slot_function()
        finally:
            self._unlock_action_buttons()
