from contextlib import contextmanager


INDICATOR_BORDER_STYLE = "border: 1px solid black;"


class ListenerSet:
    def __init__(self):
        self._callbacks = []

    def add(self, callback):
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def remove(self, callback):
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    def notify(self, *args):
        for callback in list(self._callbacks):
            try:
                callback(*args)
            except RuntimeError:
                self.remove(callback)
            except Exception as error:
                print(f"[WARN] Panel synchronization callback failed: {error}")


class SyncGuard:
    def __init__(self, keys=()):
        self._flags = {key: False for key in keys}

    @contextmanager
    def enter(self, key):
        if self._flags.get(key):
            yield False
            return
        self._flags[key] = True
        try:
            yield True
        finally:
            self._flags[key] = False


def _set_with_blocked_signals(widget, setter, value):
    if widget is None:
        return
    previous = widget.blockSignals(True)
    try:
        setter(value)
    finally:
        widget.blockSignals(previous)


def set_checkbox_checked(checkbox, checked):
    if checkbox is not None and checkbox.isChecked() != bool(checked):
        _set_with_blocked_signals(checkbox, checkbox.setChecked, bool(checked))


def set_line_edit_text(line_edit, text):
    text = str(text or "")
    if line_edit is not None and line_edit.text() != text:
        _set_with_blocked_signals(line_edit, line_edit.setText, text)


def set_widget_stylesheet(widget, stylesheet):
    if widget is None:
        return
    target = stylesheet or ""
    current = widget.styleSheet() if hasattr(widget, "styleSheet") else None
    if current != target:
        widget.setStyleSheet(target)


def set_indicator_color(indicator, color):
    set_widget_stylesheet(
        indicator,
        f"background-color: {color}; {INDICATOR_BORDER_STYLE}",
    )


def set_indicator_state(indicator, status_key, state):
    if indicator is None:
        return
    if hasattr(indicator, "setProperty"):
        indicator.setProperty(status_key, state)
    color = "green" if state == "ok" else "red" if state == "error" else "lightgray"
    set_indicator_color(indicator, color)
