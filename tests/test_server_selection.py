import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from woacc_tracker.core import server_process
from woacc_tracker.source_table import SourceTable
import tkinter as tk


class SharedPorts(unittest.TestCase):
    def test_only_running_instance_is_online(self):
        with tempfile.TemporaryDirectory() as d:
            first,second = Path(d)/'server_2',Path(d)/'server_3'
            for folder in (first,second):
                folder.mkdir()
                (folder/'server.json').write_text(json.dumps(dict(tcp_port=9702,udp_port=9702)))
            proc=Mock()
            proc.name.return_value='AssettoCorsaEVOServer.exe'
            owners={(socket.SOCK_STREAM,9702):{42},(socket.SOCK_DGRAM,9702):{42}}
            def online(folder):
                return server_process.server_process_status(dict(path=str(folder/'result'),sim='evo'))['is_online']
            with patch.object(server_process,'_socket_owners',return_value=owners),patch.object(server_process.psutil,'Process',return_value=proc):
                for active,inactive in ((second,first),(first,second)):
                    proc.exe.return_value=str(active/'AssettoCorsaEVOServer.exe')
                    self.assertTrue(online(active))
                    self.assertFalse(online(inactive))
                proc.exe.side_effect=server_process.psutil.AccessDenied(42)
                self.assertFalse(online(first))


class TableTest(unittest.TestCase):
    def test_order_and_search_keep_source_ids(self):
        try:
            root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        self.addCleanup(root.destroy)
        grid=SourceTable(root,lambda key,default:default)
        def fill():
            grid.clear()
            for i,name in enumerate(('Test 10','Test 2','Free Roam')):
                grid.add(i,dict(name=name,sim='evo',enabled=i!=1,path='server_'+str(i),announce_name='Italia'),['Qualifica città'] if i==2 else [],False)
            grid.refresh_view()
        fill()
        grid.selection_set('2')
        grid.sort_by('name')
        self.assertEqual(grid.get_children(),('2','1','0'))
        self.assertEqual(grid.selection(),('2',))
        grid.sort_by('name')
        self.assertEqual(grid.get_children(),('0','1','2'))
        grid.query.set('evo citta')
        self.assertEqual(grid.get_children(),('2',))
        grid.query.set('server_1')
        self.assertFalse(grid.selection())
        self.assertEqual(grid.get_children(),('1',))
        grid.query.set('missing')
        self.assertFalse(grid.get_children())
        fill()
        self.assertFalse(grid.get_children())
        grid.reset_view()
        self.assertEqual(grid.get_children(),('0','1','2'))
        for col in grid.labels:
            grid.sort_by(col)
            grid.sort_by(col)
            self.assertEqual(set(grid.get_children()),{'0','1','2'})
        grid.sort_by('enabled')
        self.assertEqual(grid.get_children()[0],'1')

    def test_badges_follow_visible_sources(self):
        root=tk.Tk()
        self.addCleanup(root.destroy)
        root.attributes("-alpha",0.0)
        root.geometry("1100x320")
        grid=SourceTable(root,lambda k,d:d)
        for i in range(40):
            grid.add(i,dict(name="S"+str(i),session_notify_enabled=True,
                session_notify_webhook_url="https://discord.com/api/webhooks/123/test" if i else "",
                announce_records=True,license_enabled=True),["Cup"],True)
        grid.refresh_view()
        root.update()
        self.assertEqual(grid["columns"][0],"sim")
        self.assertEqual(grid["columns"][-6:],tuple(grid.symbols))
        self.assertEqual(grid.indicators["0"]["session"][0],1)
        self.assertEqual(grid.indicators["1"]["session"][0],2)
        self.assertEqual(grid.indicators["1"]["prequal"][0],2)
        self.assertEqual(grid.indicators["1"]["live"][0],1)
        def check(iid):
            root.update()
            for col in ("record","session","license","live","enabled","prequal"):
                x,y,w,h=grid.bbox(iid,col)
                self.assertTrue(any(b.winfo_ismapped() and x<=b.winfo_x()<x+w and y<=b.winfo_y()<y+h for b in grid.badges),col)
        check("0")
        grid.yview_moveto(1)
        check("39")
        grid.sort_by("name")
        grid.query.set("S35")
        check("35")
        self.assertEqual(sum(b.winfo_ismapped() for b in grid.badges),6)
        grid.badges[0].event_generate("<Button-1>",x=6,y=6)
        self.assertEqual(grid.selection(),("35",))
        grid.query.set("none")
        root.update()
        self.assertFalse(any(b.winfo_ismapped() for b in grid.badges))

class RecordTests(unittest.TestCase):
    def test_record_indicator(self):
        from woacc_tracker.source_table import record_status
        def status(**values):
            return record_status(values,lambda k,d:d)
        settings=dict(announce_records=True, record_window_started_at='2027-01-02T10:00:00',
                      name='Sample',discord_webhook_url='https://discord.com/api/webhooks/123456/example-test')
        self.assertEqual(status(**settings)[0],2)
        for key in ('discord_webhook_url','record_window_started_at','name'):
            self.assertEqual(status(**{**settings,key:''})[0],1)
        self.assertEqual(status(**settings,enabled=False)[0],1)
        self.assertEqual(status(**{**settings,'announce_records':False})[0],0)
        self.assertEqual(status(**{**settings,'discord_webhook_url':'https://discord.com/api/webhooks/abc'})[0],1)
