import sys
import os
import struct
import wave
import numpy as np
from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, 
                             QHBoxLayout, QTreeWidget, QTreeWidgetItem, 
                             QTableWidget, QTableWidgetItem, QSplitter, 
                             QPushButton, QFileDialog, QMessageBox, QLabel,
                             QProgressBar, QCheckBox)
from PyQt6.QtCore import Qt, QThread, pyqtSignal

# ==============================================================================
# 1. POPRAWIONY SILNIK BINARNEGO PAKOWANIA SF2 (ZGODNY Z FLUIDSYNTH)
# ==============================================================================
class SF2MultiPacker:
    """Klasa kompilująca dynamiczną listę próbek do natywnego formatu SoundFont 2.04"""
    
    @staticmethod
    def chunk(chunk_id: bytes, data: bytes) -> bytes:
        """Tworzy podstawowy chunk RIFF (ID + Długość + Dane + Padding)"""
        padding = b'\x00' if len(data) % 2 != 0 else b''
        header = struct.pack('<4sI', chunk_id, len(data))
        return header + data + padding

    def create_info(self, bank_name: str) -> bytes:
        """Tworzy sekcję INFO z wymuszonym parzystym rozmiarem pod-chunków tekstowych"""
        ifil = self.chunk(b'ifil', struct.pack('<HH', 2, 4))  # Wersja SF2.04
        isng = self.chunk(b'isng', b'EMU8000\x00')
        
        # Wymuszenie parzystej długości dla INAM
        inam_bytes = bank_name.encode('ascii', errors='ignore') + b'\x00'
        if len(inam_bytes) % 2 != 0:
            inam_bytes += b'\x00'
        inam = self.chunk(b'INAM', inam_bytes)
        
        # Wymuszenie parzystej długości dla IENG
        ieng_bytes = b'PySF2 Engine\x00'
        if len(ieng_bytes) % 2 != 0:
            ieng_bytes += b'\x00'
        ieng = self.chunk(b'IENG', ieng_bytes)
        
        return self.chunk(b'LIST', b'INFO' + ifil + isng + inam + ieng)

    def write_sf2(self, file_path: str, bank_name: str, samples: list):
        """Główny kompilator: konwertuje pamięć RAM na fizyczny plik .sf2"""
        if not samples:
            raise ValueError("Brak próbek w projekcie do wyeksportowania.")
        
        info_section = self.create_info(bank_name)
        
        all_audio_bytes = b''
        sample_positions = []
        current_sample_offset = 0
        
        for s in samples:
            audio_bytes = s["data"].tobytes()
            length_in_samples = s["length"]
            
            sample_positions.append({
                "name": s["name"],
                "start": current_sample_offset,
                "end": current_sample_offset + length_in_samples,
                "rate": s["rate"]
            })
            all_audio_bytes += audio_bytes
            current_sample_offset += length_in_samples
            
        all_audio_bytes += b'\x00' * 92  # Wymagany terminal sekcji audio
        sdta_section = self.chunk(b'LIST', b'sdta' + self.chunk(b'smpl', all_audio_bytes))
        
        N = len(samples)
        
        # 1. phdr
        phdr_data = b''
        for i, pos in enumerate(sample_positions):
            clean_name = os.path.splitext(pos["name"])[0][:20].encode('ascii', errors='ignore')
            phdr_data += struct.pack('<20sHHHIII', clean_name.ljust(20, b'\x00'), i, 0, i, 0, 0, 0)
        phdr_data += struct.pack('<20sHHHIII', b'EOP'.ljust(20, b'\x00'), 0, 0, N, 0, 0, 0)
        
        # 2. pbag
        pbag_data = b''
        for i in range(N):
            pbag_data += struct.pack('<HH', i, 0)
        pbag_data += struct.pack('<HH', N, 0)
        
        # 3. pmod
        pmod_data = b'\x00' * 10
        
        # 4. pgen
        pgen_data = b''
        for i in range(N):
            pgen_data += struct.pack('<HH', 41, i)
        pgen_data += struct.pack('<HH', 0, 0)
        
        # 5. inst
        inst_data = b''
        for i, pos in enumerate(sample_positions):
            clean_name = f"Inst_{os.path.splitext(pos['name'])[0]}"[:20].encode('ascii', errors='ignore')
            inst_data += struct.pack('<20sH', clean_name.ljust(20, b'\x00'), i)
        inst_data += struct.pack('<20sH', b'EOI'.ljust(20, b'\x00'), N)
        
        # 6. ibag
        ibag_data = b''
        for i in range(N):
            ibag_data += struct.pack('<HH', i, 0)
        ibag_data += struct.pack('<HH', N, 0)
        
        # 7. imod
        imod_data = b'\x00' * 10
        
        # 8. igen
        igen_data = b''
        for i in range(N):
            igen_data += struct.pack('<HH', 53, i)
        igen_data += struct.pack('<HH', 0, 0)
        
        # 9. shdr
        shdr_data = b''
        for i, pos in enumerate(sample_positions):
            clean_name = pos["name"][:20].encode('ascii', errors='ignore')
            shdr_data += struct.pack(
                '<20sIIIIIBbHH',
                clean_name.ljust(20, b'\x00'),
                pos["start"],
                pos["end"],
                pos["start"],
                pos["end"],
                pos["rate"],
                60,
                0,
                0,
                1
            )
        shdr_data += struct.pack('<20sIIIIIBbHH', b'EOS'.ljust(20, b'\x00'), 0, 0, 0, 0, 0, 0, 0, 0, 0)

        pdta_section = self.chunk(b'LIST', b'pdta' + 
            self.chunk(b'phdr', phdr_data) + self.chunk(b'pbag', pbag_data) +
            self.chunk(b'pmod', pmod_data) + self.chunk(b'pgen', pgen_data) +
            self.chunk(b'inst', inst_data) + self.chunk(b'ibag', ibag_data) +
            self.chunk(b'imod', imod_data) + self.chunk(b'igen', igen_data) +
            self.chunk(b'shdr', shdr_data)
        )
        
        final_riff_packet = self.chunk(b'RIFF', b'sfbk' + info_section + sdta_section + pdta_section)
        
        with open(file_path, 'wb') as f:
            f.write(final_riff_packet)


# ==============================================================================
# 2. WĄTEK TŁA: IMPORT I OPCJONALNA NORMALIZACJA (DSP)
# ==============================================================================
class AudioImportWorker(QThread):
    progress_changed = pyqtSignal(int, int) 
    sample_loaded = pyqtSignal(dict)       
    finished_all = pyqtSignal(int)          

    def __init__(self, file_paths, normalize=True):
        super().__init__()
        self.file_paths = file_paths
        self.normalize = normalize  # Flag określająca czy odpalać algorytm DSP

    def run(self):
        success_count = 0
        total_files = len(self.file_paths)

        for idx, path in enumerate(self.file_paths):
            self.progress_changed.emit(idx + 1, total_files)
            try:
                with wave.open(path, 'rb') as w:
                    params = w.getparams()
                    if params.sampwidth != 2:  # Wsparcie dla 16-bit PCM
                        continue
                    
                    raw_frames = w.readframes(params.nframes)
                    audio_data = np.frombuffer(raw_frames, dtype=np.int16).copy()
                    
                    # --- OPCJONALNA NORMALIZACJA ---
                    is_normalized_text = "Zachowano oryginalny"
                    if self.normalize:
                        max_val = np.max(np.abs(audio_data))
                        if max_val > 0:
                            scale_factor = 32767.0 / max_val
                            audio_data = (audio_data * scale_factor).astype(np.int16)
                            is_normalized_text = "Znormalizowano do Peak 0dB"

                    file_name = os.path.basename(path)
                    
                    self.sample_loaded.emit({
                        "name": file_name,
                        "rate": params.framerate,
                        "data": audio_data,
                        "length": len(audio_data),
                        "dsp_status": is_normalized_text
                    })
                    success_count += 1
            except Exception as e:
                print(f"Błąd odczytu {path}: {e}")
                continue

        self.finished_all.emit(success_count)


# ==============================================================================
# 3. WARSTWA INTERFEJSU GRAFICZNEGO (PyQt6 GUI)
# ==============================================================================
class SF2StudioPro(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PySF2 Studio Professional v1.3")
        self.setGeometry(100, 100, 1050, 650)
        
        self.imported_samples = []
        self.packer = SF2MultiPacker()

        self.init_ui()

    def init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)

        # --- PANEL KONTROLNY (GÓRA) ---
        top_bar = QHBoxLayout()
        
        self.btn_add_files = QPushButton("➕ Dodaj pliki WAV")
        self.btn_add_files.clicked.connect(self.import_files)
        top_bar.addWidget(self.btn_add_files)

        self.btn_add_dir = QPushButton("📂 Importuj folder sampli")
        self.btn_add_dir.clicked.connect(self.import_directory)
        top_bar.addWidget(self.btn_add_dir)

        # NOWOŚĆ: Przełącznik kontroli normalizacji głośności
        self.chk_normalize = QCheckBox("Automatyczna normalizacja amplitudy (Peak 0dB)")
        self.chk_normalize.setChecked(True)  # Domyślnie włączona, odznacz aby wyłączyć
        self.chk_normalize.setStyleSheet("margin-left: 15px; font-weight: bold; color: #2c3e50;")
        top_bar.addWidget(self.chk_normalize)

        main_layout.addLayout(top_bar)

        # Pasek postępu
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        main_layout.addWidget(self.progress_bar)

        # --- PANEL CENTRALNY (SPLITTER) ---
        splitter = QSplitter(Qt.Orientation.Horizontal)
        main_layout.addWidget(splitter)

        # Drzewo struktury
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Struktura banku brzmień")
        self.root_presets = QTreeWidgetItem(self.tree, ["⚡ Presety wirtualne (MIDI Program Change)"])
        self.root_instruments = QTreeWidgetItem(self.tree, ["🎹 Instrumenty wewnętrzne (Mapy stref)"])
        self.root_samples = QTreeWidgetItem(self.tree, ["🔊 Zaimportowane próbki PCM"])
        self.tree.expandAll()
        splitter.addWidget(self.tree)

        # Panel właściwości (Prawa strona)
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        
        self.status_label = QLabel("Dodaj próbki audio, aby wygenerować automatyczną mapę struktury.")
        self.status_label.setWordWrap(True)
        right_layout.addWidget(self.status_label)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Właściwość generatora", "Wartość"])
        self.table.horizontalHeader().setStretchLastSection(True)
        right_layout.addWidget(self.table)

        # Przycisk eksportu finalnego pliku SF2
        self.btn_export = QPushButton("💾 EKSPORTUJ CAŁY PROJEKT DO .SF2")
        self.btn_export.setStyleSheet("background-color: #27ae60; color: white; font-weight: bold; padding: 12px; font-size: 13px;")
        self.btn_export.clicked.connect(self.export_project_to_sf2)
        right_layout.addWidget(self.btn_export)

        splitter.addWidget(right_panel)
        splitter.setSizes([380, 670])

        self.tree.itemClicked.connect(self.show_properties)

    def import_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Wybierz pliki WAV", "", "Wave Files (*.wav)")
        if files: self.start_worker(files)

    def import_directory(self):
        directory = QFileDialog.getExistingDirectory(self, "Wybierz folder z samplami")
        if directory:
            paths = [os.path.join(r, f) for r, _, fs in os.walk(directory) for f in fs if f.lower().endswith('.wav')]
            if paths: self.start_worker(paths)
            else: QMessageBox.warning(self, "Pusty katalog", "Nie znaleziono odpowiednich plików .wav.")

    def start_worker(self, paths):
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.btn_add_files.setEnabled(False)
        self.btn_add_dir.setEnabled(False)

        # Odczytujemy stan CheckBoxa z GUI i przekazujemy flagę do wątku tła
        should_normalize = self.chk_normalize.isChecked()
        self.worker = AudioImportWorker(paths, normalize=should_normalize)
        
        self.worker.progress_changed.connect(lambda cur, tot: (self.progress_bar.setMaximum(tot), self.progress_bar.setValue(cur)))
        self.worker.sample_loaded.connect(self.append_and_auto_build)
        self.worker.finished_all.connect(self.end_worker)
        self.worker.start()

    def end_worker(self, count):
        self.progress_bar.setVisible(False)
        self.btn_add_files.setEnabled(True)
        self.btn_add_dir.setEnabled(True)
        QMessageBox.information(self, "Sukces", f"Pomyślnie zaimportowano pliki: {count}")

    def append_and_auto_build(self, sample_info):
        self.imported_samples.append(sample_info)
        base = os.path.splitext(sample_info["name"])[0]

        # Węzeł Próbki
        s_node = QTreeWidgetItem(self.root_samples, [sample_info["name"]])
        s_node.setData(0, Qt.ItemDataRole.UserRole, {"type": "sample", "data": sample_info})

        # Węzeł Instrumentu
        inst_name = f"Inst_{base}"
        i_node = QTreeWidgetItem(self.root_instruments, [inst_name])
        i_node.setData(0, Qt.ItemDataRole.UserRole, {"type": "instrument", "sample": sample_info["name"]})

        # Węzeł Presetu
        pc_idx = len(self.imported_samples) - 1
        p_node = QTreeWidgetItem(self.root_presets, [f"{pc_idx:03d}: {base}"])
        p_node.setData(0, Qt.ItemDataRole.UserRole, {"type": "preset", "inst": inst_name})

        self.tree.expandAll()

    def show_properties(self, item, col):
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        self.table.setRowCount(0)
        if not meta: return

        self.status_label.setText(f"Wybrana struktura: {item.text(0)}")
        props = {}
        
        if meta["type"] == "sample":
            sd = meta["data"]
            props = {
                "Plik źródłowy": sd["name"], 
                "Próbkowanie": f"{sd['rate']} Hz", 
                "Rozmiar": f"{sd['length']} punktów", 
                "Stan procesu DSP": sd["dsp_status"] # Pokazuje w tabeli czy plik został zmodyfikowany
            }
        elif meta["type"] == "instrument":
            props = {"Mapa instrumentu": item.text(0), "Źródło dźwięku": meta["sample"], "Zakres strefy": "Pełny (0 - 127)"}
        elif meta["type"] == "preset":
            props = {"Preset MIDI": item.text(0), "Połączenie wewnętrzne": meta["inst"], "Sygnał wyjściowy": "Główna szyna stereo"}

        for row, (k, v) in enumerate(props.items()):
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(k))
            self.table.setItem(row, 1, QTableWidgetItem(v))

    def export_project_to_sf2(self):
        if not self.imported_samples:
            QMessageBox.warning(self, "Brak danych", "Projekt jest pusty. Zaimportuj najpierw próbki WAV!")
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self, "Zapisz gotowy instrument SoundFont 2", "", "SoundFont 2 Files (*.sf2)"
        )
        
        if file_path:
            if not file_path.lower().endswith('.sf2'):
                file_path += '.sf2'
                
            try:
                self.packer.write_sf2(
                    file_path=file_path, 
                    bank_name="PySF2_Pro_Bank", 
                    samples=self.imported_samples
                )
                QMessageBox.information(self, "Eksport udany!", f"Plik skompilowany pomyślnie:\n{file_path}")
            except Exception as e:
                QMessageBox.critical(self, "Błąd kompilatora", f"Błąd zapisu struktury binarnej:\n{str(e)}")

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = SF2StudioPro()
    win.show()
    sys.exit(app.exec())
