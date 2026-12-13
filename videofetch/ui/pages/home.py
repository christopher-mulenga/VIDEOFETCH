"""Home page: URL input and download options."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

class HomePage(ttk.Frame):
    def __init__(self, master, on_add, output_dir: str):
        super().__init__(master,padding=18); self.on_add=on_add
        self.output_dir=tk.StringVar(value=output_dir); self.url=tk.StringVar()
        self.kind=tk.StringVar(value="video"); self.quality=tk.StringVar(value="best")
        self.columnconfigure(1,weight=1)
        ttk.Label(self,text="Download media",style="Heading.TLabel").grid(row=0,column=0,columnspan=3,sticky="w",pady=(0,16))
        entry=ttk.Entry(self,textvariable=self.url); ttk.Label(self,text="YouTube URL").grid(row=1,column=0,sticky="w",pady=6)
        entry.grid(row=1,column=1,columnspan=2,sticky="ew",pady=6); entry.focus_set()
        ttk.Label(self,text="Download type").grid(row=2,column=0,sticky="w",pady=6)
        ttk.Combobox(self,textvariable=self.kind,values=("video","audio"),state="readonly",width=14).grid(row=2,column=1,sticky="w",pady=6)
        ttk.Label(self,text="Video quality").grid(row=3,column=0,sticky="w",pady=6)
        ttk.Combobox(self,textvariable=self.quality,values=("best","1080p","720p","480p","360p"),state="readonly",width=14).grid(row=3,column=1,sticky="w",pady=6)
        ttk.Label(self,text="Save to").grid(row=4,column=0,sticky="w",pady=6)
        ttk.Entry(self,textvariable=self.output_dir).grid(row=4,column=1,sticky="ew",pady=6)
        ttk.Button(self,text="Browse...",command=self._browse).grid(row=4,column=2,padx=(8,0))
        ttk.Button(self,text="Add to download queue",style="Accent.TButton",command=self._submit).grid(row=5,column=1,sticky="w",pady=(18,8))
        ttk.Label(self,text="FFmpeg may be required to merge separate streams or extract audio.",wraplength=650).grid(row=6,column=0,columnspan=3,sticky="w",pady=(12,0))
    def _browse(self):
        selected=filedialog.askdirectory(initialdir=self.output_dir.get() or str(Path.home()))
        if selected: self.output_dir.set(selected)
    def _submit(self):
        url,folder=self.url.get().strip(),self.output_dir.get().strip()
        if not url: messagebox.showwarning("Missing URL","Enter a YouTube URL first.",parent=self); return
        if not folder: messagebox.showwarning("Missing folder","Choose an output folder.",parent=self); return
        try: self.on_add(url,self.kind.get(),self.quality.get(),folder); self.url.set("")
        except Exception as exc: messagebox.showerror("Could not queue download",str(exc),parent=self)
