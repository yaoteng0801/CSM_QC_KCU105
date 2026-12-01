from PyQt5 import QtWidgets
from PyQt5.QtCore import Qt
from functools import partial

def create_checkbox(label, row, column, width, slot_function, setchecked=False, layout=None):
    if layout is None:
        raise ValueError("Layout must be provided for checkbox placement.")
    checkbox = QtWidgets.QCheckBox()
    checkbox.setText(label)
    checkbox.setChecked(setchecked)
    layout.addWidget(checkbox, row, column, 1, width)
    checkbox.stateChanged.connect(slot_function)
    return checkbox

def create_button(
    label,
    *args,
    slot_function=None,
    layout=None,
    row=None,
    column=None,
    width=None,
    button_locker=None,
    action_buttons=None,
    use_sync_lock=False,
    managed_by_lock=True,
):
    # Accept both the legacy positional form
    #   create_button(label, row, column, width, slot, layout=...)
    # and the newer callback-first form
    #   create_button(label, slot, layout=..., row=..., column=..., width=...).
    if len(args) == 1 and callable(args[0]) and slot_function is None:
        slot_function = args[0]
    elif len(args) == 4 and slot_function is None:
        row, column, width, slot_function = args
    elif args:
        raise TypeError("Unsupported create_button argument combination")

    if layout is None:
        raise ValueError("Layout must be provided for button placement.")
    if slot_function is None:
        raise ValueError("A button callback must be provided.")

    if use_sync_lock and button_locker is not None:
        callback = lambda _checked=False, fn=slot_function: button_locker._run_locked_action(fn)
    else:
        callback = slot_function

    button = QtWidgets.QPushButton()
    button.setText(label)
    # button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
    if row is not None and column is not None and width is not None:
        layout.addWidget(button, row, column, 1, width)
    else:
        layout.addWidget(button)

    button.clicked.connect(callback)

    if action_buttons is not None and managed_by_lock:
        action_buttons.append(button)

    return button

def create_combobox(label, row, column, width, slot_function, options=None,value=0, layout=None):
    if layout is None:
        raise ValueError("Layout must be provided for combobox placement.")
    if options is None:
        options = []

    qlabel = QtWidgets.QLabel(label)
    layout.addWidget(qlabel, row, column, 1, width)

    combobox = QtWidgets.QComboBox()
    combobox.addItems(options)
    combobox.setCurrentIndex(value if 0 <= value < len(options) else 0)
    layout.addWidget(combobox, row, column + 1, 1, width)

    combobox.currentIndexChanged[int].connect(slot_function)
    return combobox
