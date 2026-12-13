"""Queue and download-history table."""
from tkinter import ttk

class DownloadsPage(ttk.Frame):
    def __init__(self,master,on_cancel,on_remove):
        super().__init__(master,padding=12); self.on_cancel=on_cancel; self.on_remove=on_remove
        self.columnconfigure(0,weight=1); self.rowconfigure(1,weight=1)
        bar=ttk.Frame(self); bar.grid(row=0,column=0,sticky="ew",pady=(0,10))
        ttk.Button(bar,text="Cancel selected",command=self._cancel).pack(side="left",padx=(0,6))
        ttk.Button(bar,text="Remove selected",command=self._remove).pack(side="left")
        self.tree=ttk.Treeview(self,columns=("title","type","state","progress","quality","location"),show="headings",selectmode="browse")
        labels={"title":"Title / URL","type":"Type","state":"Status","progress":"Progress","quality":"Quality","location":"Saved file"}
        widths={"title":260,"type":70,"state":100,"progress":90,"quality":80,"location":260}
        for col,label in labels.items():
            self.tree.heading(col,text=label); self.tree.column(col,width=widths[col],minwidth=55,anchor="w")
        self.tree.grid(row=1,column=0,sticky="nsew")
        scroll=ttk.Scrollbar(self,orient="vertical",command=self.tree.yview); scroll.grid(row=1,column=1,sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
    def _selected_id(self):
        selection=self.tree.selection()
        if not selection: return None
        tags=self.tree.item(selection[0],"tags"); return tags[0] if tags else None
    def set_records(self,records):
        selected=self._selected_id(); self.tree.delete(*self.tree.get_children())
        for record in records:
            p=record.progress; percent=f"{p.percent:.1f}%" if p and p.percent is not None else "-"
            result=record.result; title=result.title if result and result.title else record.url
            filepath=result.filepath if result else ""
            item=self.tree.insert("","end",values=(title,record.download_type,record.state.value,percent,record.quality,filepath),tags=(record.download_id,))
            if record.download_id==selected: self.tree.selection_set(item)
    def _cancel(self):
        item=self._selected_id()
        if item: self.on_cancel(item)
    def _remove(self):
        item=self._selected_id()
        if item: self.on_remove(item)
