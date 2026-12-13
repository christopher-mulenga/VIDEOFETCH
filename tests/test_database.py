"""Tests for SQLite persistence."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from videofetch.data.database import DownloadDatabase

class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.db=DownloadDatabase(Path(self.temp.name)/"test.sqlite3")
    def tearDown(self): self.temp.cleanup()
    def test_save_and_list_download(self):
        record=SimpleNamespace(download_id="abc",url="https://youtu.be/dQw4w9WgXcQ",
            download_type="video",quality="720p",output_dir=self.temp.name,
            result=SimpleNamespace(filepath="/tmp/video.mp4",title="Example"),
            state=SimpleNamespace(value="completed"),error=None,error_type=None)
        self.db.save_download(record); rows=self.db.list_downloads()
        self.assertEqual(len(rows),1); self.assertEqual(rows[0]["title"],"Example")
        self.assertEqual(rows[0]["state"],"completed")
    def test_settings_round_trip(self):
        self.db.set_setting("max_concurrent","3")
        self.assertEqual(self.db.get_setting("max_concurrent"),"3")
        self.assertEqual(self.db.get_setting("missing","fallback"),"fallback")
    def test_delete_and_clear(self):
        record=SimpleNamespace(download_id="abc",url="u",download_type="video",quality="best",
            output_dir=self.temp.name,result=None,state=SimpleNamespace(value="failed"),
            error="bad",error_type="RuntimeError")
        self.db.save_download(record)
        self.assertTrue(self.db.delete_download("abc")); self.assertFalse(self.db.delete_download("abc"))
        self.assertEqual(self.db.clear_history(),0)
    def test_invalid_limit(self):
        with self.assertRaises(ValueError): self.db.list_downloads(0)

if __name__=="__main__": unittest.main()
