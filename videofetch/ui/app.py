"""Main Tkinter application and thread-safe manager integration."""
from __future__ import annotations
import queue
import tkinter as tk
from tkinter import ttk,messagebox
from pathlib import Path
from types import SimpleNamespace
from videofetch.config import DATABASE_PATH,default_output_directory
from videofetch.core.download_manager import DownloadManager,DownloadState
from videofetch.data.database import DownloadDatabase
from videofetch.ui.pages.home import HomePage
from videofetch.ui.pages.downloads import DownloadsPage

class VideoFetchApp:
    def __init__(self,root:tk.Tk):
        self.root=root; root.title("VideoFetch"); root.geometry("1100x680"); root.minsize(820,520)
        self.database=DownloadDatabase(DATABASE_PATH)
        self.output_dir=self.database.get_setting("output_dir",str(default_output_directory()))
        self.max_concurrent=int(self.database.get_setting("max_concurrent","2"))
        self.events:queue.Queue=queue.Queue()
        self.manager=DownloadManager(self.output_dir,max_concurrent=self.max_concurrent,
            state_callback=lambda record:self.events.put(("state",record)),
            progress_callback=lambda record,info:self.events.put(("progress",record)))
        self._build_ui(); root.protocol("WM_DELETE_WINDOW",self._close); root.after(150,self._process_events)
        self._refresh()
    def _build_ui(self):
        style=ttk.Style(self.root)
        try: style.theme_use("clam")
        except tk.TclError: pass
        style.configure("Heading.TLabel",font=("Segoe UI",18,"bold"))
        shell=ttk.Frame(self.root,padding=12); shell.pack(fill="both",expand=True)
        header=ttk.Frame(shell); header.pack(fill="x",pady=(0,10))
        ttk.Label(header,text="VideoFetch",font=("Segoe UI",22,"bold")).pack(side="left")
        ttk.Label(header,text="YouTube video and audio downloader").pack(side="left",padx=14,pady=(8,0))
        tabs=ttk.Notebook(shell); tabs.pack(fill="both",expand=True)
        self.home=HomePage(tabs,self._add_download,self.output_dir)
        self.downloads=DownloadsPage(tabs,self._cancel_download,self._remove_download)
        tabs.add(self.home,text="New download"); tabs.add(self.downloads,text="Queue and history")
        self.status=tk.StringVar(value="Ready"); ttk.Label(shell,textvariable=self.status,anchor="w").pack(fill="x",pady=(8,0))
    def _add_download(self,url,kind,quality,output_dir):
        folder=Path(output_dir).expanduser(); folder.mkdir(parents=True,exist_ok=True)
        self.output_dir=str(folder); self.database.set_setting("output_dir",self.output_dir)
        download_id=self.manager.add_download(url,kind,quality,self.output_dir)
        self.status.set(f"Queued download {download_id[:8]}"); self._refresh()
    def _cancel_download(self,download_id):
        self.manager.cancel(download_id); self._refresh()
    def _remove_download(self,download_id):
        record=self.manager.get_download(download_id)
        if record and record.state not in {DownloadState.COMPLETED,DownloadState.FAILED,DownloadState.CANCELLED}:
            self.status.set("Cancel the download before removing it."); return
        self.manager.remove(download_id); self.database.delete_download(download_id); self._refresh()
    def _process_events(self):
        changed=False
        while True:
            try: kind,record=self.events.get_nowait()
            except queue.Empty: break
            self.database.save_download(record); changed=True
            if kind=="state": self.status.set(f"{record.download_id[:8]}: {record.state.value}")
        if changed: self._refresh()
        try: self.root.after(150,self._process_events)
        except tk.TclError: pass
    def _refresh(self):
        current=self.manager.list_downloads()
        current_ids={record.download_id for record in current}
        for row in self.database.list_downloads():
            if row["download_id"] in current_ids: continue
            current.append(SimpleNamespace(
                download_id=row["download_id"],url=row["url"],
                download_type=row["download_type"],quality=row["quality"],
                state=SimpleNamespace(value=row["state"]),progress=None,
                result=SimpleNamespace(title=row["title"],filepath=row["filepath"]) if row["filepath"] or row["title"] else None
            ))
        self.downloads.set_records(current)
    def _close(self):
        if not messagebox.askyesno("Exit VideoFetch","Close VideoFetch and cancel active downloads?",parent=self.root): return
        self.manager.shutdown(wait=False); self.root.destroy()

