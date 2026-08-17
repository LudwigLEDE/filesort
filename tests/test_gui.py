import tkinter

from doc_triage.gui import OLLAMA_URL, DocTriageGUI


def test_gui_module_uses_native_tk_and_local_ollama() -> None:
    assert tkinter.TkVersion >= 8.6
    assert OLLAMA_URL == "http://localhost:11434"
    assert DocTriageGUI.__doc__
