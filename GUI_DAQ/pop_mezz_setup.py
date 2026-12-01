# pop_mezz_setup.py
from PyQt5 import QtWidgets, QtCore
import functools
from pop_single_mezz import pop_single_mezz
from ASDreg import *
import os
from mezz_yaml import apply_mezz_yaml, load_mezz_yaml, save_mezz_yaml




class pop_mezz_setup(QtWidgets.QDialog):

    def open_dialog(self, dialog_class, instance, mezz_no):
        print("Configuring mezz %d"%mezz_no)
        dialog = dialog_class(
            instance,
            self,
            asd_main_thr_changed_callback=self.asd_main_thr_changed_callback,
        )
        result = dialog.exec_()  # exec_() for modal behavior, show() for non-modal

        # After closing the mezz pop-up, ask if settings should be copied to other mezz instances
        if result == QtWidgets.QDialog.Accepted:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Copy Configuration",
                "Do you want to copy these configurations to all mezz (both TDCs and ASDs)?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
            )
            if reply == QtWidgets.QMessageBox.Yes:
                self.copy_TDC_settings(mezz_no)
                print("Configurations shared to all mezz, ready for JTAG config")
            else:
                print("Mezz%d settings applied in GUI, ready for JTAG config"%mezz_no)



    def copy_TDC_settings(self, mezz_no):
        for j in range(len(self.CSM_list)):
            for i in range(len(self.CSM_list[j].TDC_list)):
                if mezz_no!=(j*20+i):
                    for key, value in self.CSM_list[j].TDC_list[i].__dict__.items():
                        # other_instance.__dict__[key][0] = value[0]
                        if isinstance(value, list) and all(not isinstance(item, list) for item in value):
                            if key != "ASD_list":
                                self.CSM_list[j].TDC_list[i].__dict__[key][0] = self.CSM_list[mezz_no//20].TDC_list[mezz_no%20].__dict__[key][0]
                            else:
                                for k in range(len(self.CSM_list[j].TDC_list[i].ASD_list)):
                                    for key, value in self.CSM_list[j].TDC_list[i].ASD_list[k].__dict__.items():
                                        self.CSM_list[j].TDC_list[i].ASD_list[k].__dict__[key][0] = self.CSM_list[mezz_no//20].TDC_list[mezz_no%20].ASD_list[k].__dict__[key][0]
                                        # print(key)
                                        # print(value)



    def __init__(
        self,
        CSM_list,
        parent=None,
        asd_main_thr_changed_callback=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Mezz Config")
        self.CSM_list = CSM_list
        self.asd_main_thr_changed_callback = asd_main_thr_changed_callback
        self.resize(600, 400)
        self.setup_UI()

    def setup_UI(self):
        sectionLayout = QtWidgets.QVBoxLayout(self)
        buttonWindow = QtWidgets.QWidget()
        buttonWindow.setSizePolicy(QtWidgets.QSizePolicy.MinimumExpanding, QtWidgets.QSizePolicy.Preferred)
        self.gridLayout = QtWidgets.QGridLayout(buttonWindow)

        row = 0
        column = 0

        for j in range(len(self.CSM_list)):
            for i in range(len(self.CSM_list[j].TDC_list)):
                self.create_button('Mezz%d'%(i+20*j),row, column, 1, 
                    functools.partial(self.open_dialog, pop_single_mezz, self.CSM_list[j].TDC_list[i],j*20+i),layout = self.gridLayout)
                column += 1
                if column ==10:
                    row +=1
                    column = 0

        row += 1
        column = 0
        self.pushButton_TDC_setup = self.create_button("Save_setup", row, column, 2, self.save_settings, layout = self.gridLayout)

        column += 2
        self.pushButton_TDC_setup = self.create_button("Load_setup", row, column, 2, self.load_settings, layout = self.gridLayout)

        column += 2
        self.pushButton_TDC_setup = self.create_button("Save_default", row, column, 2, self.save_settings_default, layout = self.gridLayout)

        column += 2
        self.pushButton_TDC_setup = self.create_button("Load_default", row, column, 2, self.read_settings_default, layout = self.gridLayout)

        # Add the button window to the main section layout
        sectionLayout.addWidget(buttonWindow)




    def save_settings(self):
        options = QtWidgets.QFileDialog.Options()
        options |= QtWidgets.QFileDialog.DontUseNativeDialog
        file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save Mezz Settings",
            self._settings_directory(),
            "YAML Files (*.yml *.yaml);;All Files (*)",
            options=options,
        )
        if file_path:
            if not file_path.lower().endswith((".yml", ".yaml")):
                file_path += ".yml"
            self.save_settings_to_file(file_path)
        else:
            print("Settings saving canceled.")

    def load_settings(self):
        options = QtWidgets.QFileDialog.Options()
        options |= QtWidgets.QFileDialog.DontUseNativeDialog
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Load Mezz Settings",
            self._settings_directory(),
            "YAML Files (*.yml *.yaml);;All Files (*)",
            options=options,
        )
        if file_path:
            self.read_settings_from_file(file_path)
        else:
            print("Settings loading canceled.")

    # Compatibility name retained for older callers.
    read_settings = load_settings

    @staticmethod
    def _settings_directory():
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "Mezz_setup")

    def save_settings_default(self):
        folder_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Mezz_setup_default")
        self.save_settings_to_file(os.path.join(folder_path, "mezz_settings_default.yml"))

    def read_settings_default(self):
        file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "Mezz_setup_default",
            "mezz_settings_default.yml",
        )
        self.read_settings_from_file(file_path)

    def read_settings_from_file(self, file_path, confirm=True):
        if confirm:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Load Settings",
                f"Do you want to load settings from {file_path}?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                print("Settings loading canceled.")
                return False
        try:
            count = apply_mezz_yaml(self.CSM_list, load_mezz_yaml(file_path))
        except Exception as error:
            QtWidgets.QMessageBox.critical(self, "Error", str(error))
            return False
        print(f"Loaded {count} TDC/ASD settings from {file_path}")
        return True
                            

    def populate_instance(self,file_path, instance):
        with open(file_path, 'r') as file:
            for line in file:
                if not line.strip():
                    continue  # Skip empty lines
                key, value = line.strip().split(",", 1)
                key, value = key.strip(), value.strip()
                if hasattr(instance, key):
                    # Update the list attribute
                    attr = getattr(instance, key)
                    if isinstance(attr, list):
                        attr[0] = value  # Update the first element of the list
                    else:
                        setattr(instance, key, value)



    def save_settings_to_file(self, file_path, confirm=True):
        if confirm:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Save Settings",
                f"Do you want to save settings to {file_path}?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                print("Settings saving canceled.")
                return False
        try:
            saved_path = save_mezz_yaml(file_path, self.CSM_list)
        except Exception as error:
            QtWidgets.QMessageBox.critical(self, "Error", str(error))
            return False
        print("All setups are saved to " + saved_path)
        return True


        


    def create_button(self, label, row, column, width,slot_function, layout=None):
        if layout is None:
            raise ValueError("Layout must be provided for button placement.")
        button = QtWidgets.QPushButton()
        button.setText(label)
        layout.addWidget(button, row, column, 1, width)
        button.clicked.connect(slot_function)
        return button
        
