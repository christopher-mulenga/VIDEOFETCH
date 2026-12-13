"""Launch VideoFetch."""
import tkinter as tk
from tkinter import messagebox
from videofetch.ui.app import VideoFetchApp

def main() -> None:
    root=tk.Tk()
    try:
        VideoFetchApp(root)
        root.mainloop()
    except Exception as exc:
        try: messagebox.showerror("VideoFetch startup error",str(exc))
        except tk.TclError: print(f"VideoFetch startup error: {exc}")
        raise

if __name__=="__main__": main()
