import json
from datetime import datetime
import tempfile
import unittest
from unittest.mock import patch

from woacc_tracker.core.database import Database
from woacc_tracker.core.licenses import change_license, process_license_notifications
from woacc_tracker.core.prequal import standings, save_event, publish_due
from woacc_tracker.web.app import create_app


class CompetitionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = db = Database(tmp.name+"/test.db")
        db.init_schema()
        db.init_schema()
        db.execute("INSERT INTO drivers(steam_id,display_name) VALUES('S123','Tester')")
        for i in [1,2,3]:
            sim = "acc" if i<3 else "evo"
            db.execute("""INSERT INTO import_sources(name,path,sim,license_enabled,license_levels_json)
                       VALUES('Test',?,?,1,?)""",(str(i),sim,json.dumps([dict(name="PRO",time_ms=99000)])))
            db.execute("INSERT INTO servers(server_key,server_name,track_name,track_layout,sim) VALUES(?,'Test','Spa','GP',?)",(str(i),sim))
            db.execute("""INSERT INTO sessions(server_id,source_id,file_hash,file_path,session_type,session_datetime,sim)
                       VALUES(?,?,?,'','Q',?,?)""",(i,i,str(i),f"2026-01-0{i}T10:00:00",sim))
            db.execute("""INSERT INTO session_entries(session_id,driver_id,driver_guid_key,car_key,car_name,best_lap_ms)
                       VALUES(?,1,'x','y','car',90000)""",(i,))
        for i,n,ms,v in [(1,1,70000,0),(1,2,90000,1),(2,1,80000,1),(2,2,75000,1),(3,1,40000,1)]:
            db.execute("INSERT INTO laps(entry_id,lap_number,lap_time_ms,is_valid) VALUES(?,?,?,?)",(i,n,ms,v))
        self.event = dict(sim="acc",sources=[1,2],name="Cup",track="Spa",layout="GP",start="2026-01-01",
                          end="2026-01-05",time="20:00",limit=2,count=2,quota="valid",groups={},license=None,hook="")
        self.client = create_app(db,{"tracker_mode":"both","default_sim":"acc","sources":[]}).test_client()

    def test_single_source_per_sim(self):
        from woacc_tracker.core.config import select_license_source
        sources = [dict(sim=sim,license_enabled=True) for sim in ["acc","acc","evo"]]
        select_license_source(sources,sources[1])
        self.assertEqual([s["license_enabled"] for s in sources],[False,True,True])

    @patch("woacc_tracker.core.licenses.post_license_notification",return_value=(True,"ok"))
    def test_license_follows_driver(self,post):
        db = self.db
        def award(sid):
            src = dict(db.one("SELECT * FROM import_sources WHERE id=?",(sid,)))
            src["license_webhook_url"]="mock"
            process_license_notifications(db,sid,sid,src)
        award(1)
        db.execute("UPDATE import_sources SET license_enabled=0 WHERE id=1")
        db.execute("UPDATE servers SET track_name='Monza' WHERE id=2")
        db.execute("UPDATE session_entries SET best_lap_ms=80000 WHERE session_id=2")
        db.execute("INSERT INTO license_track_levels VALUES('acc','Monza','GP',?)",
                   (json.dumps([dict(name='AM',time_ms=85000),dict(name='PRO',time_ms=79000)]),))
        award(2)
        self.assertEqual(post.call_count,1)
        event = dict(self.event,track="Monza",license=True,sources=[2])
        self.assertEqual(standings(db,event)["rows"][0]["category"],"PRO")
        self.assertEqual(db.one("SELECT session_id FROM current_licenses")[0],1)
        award(3)
        self.assertEqual(post.call_count,2)
        change_license(db,2,"123","Pilot","revoke")
        self.assertEqual(standings(db,event)["rows"][0]["category"],"Senza licenza")
        self.assertEqual(db.one("SELECT sim FROM current_licenses")[0],"evo")
        change_license(db,2,"123","Pilot","restore")
        self.assertEqual(standings(db,event)["rows"][0]["category"],"PRO")
        change_license(db,2,"123","Pilot","reset")
        self.assertEqual(standings(db,event)["rows"][0]["category"],"Senza licenza")
        self.assertEqual(db.one("SELECT session_id FROM license_archive")[0],1)
        award(2)
        self.assertEqual(standings(db,event)["rows"][0]["category"],"AM")

    def test_categories_per_driver_same_session(self):
        db = self.db
        for key in ("234","345"):
            driver = db.execute("INSERT INTO drivers(steam_id,display_name) VALUES(?,?)",("S"+key,"Pilot"+key)).lastrowid
            entry = db.execute("""INSERT INTO session_entries(session_id,driver_id,driver_guid_key,car_key,car_name)
                                VALUES(1,?,?,'y','car')""",(driver,key)).lastrowid
            db.execute("INSERT INTO laps(entry_id,lap_number,lap_time_ms,is_valid) VALUES(?,1,88000,1)",(entry,))
        db.execute("UPDATE import_sources SET license_levels_json=? WHERE id=1",
                   (json.dumps([dict(name="am",time_ms=110000),dict(name="PRO",time_ms=90000)]),))
        change_license(db,1,"123","Pilot","assign","PRO")
        change_license(db,1,"234","Pilot234","assign","am")
        e = dict(self.event,count=1,category_mode="license")
        rows = standings(db,e)["rows"]
        self.assertEqual([(r["category"],r["rank"]) for r in rows],[("AM",1),("PRO",1),("Senza licenza",1)])
        e.update(category_mode="manual",groups={"Junior":{"234":"Alias"},"AM":{"123":"Test"}})
        rows = standings(db,e)["rows"]
        self.assertEqual([(r["category"],r["name"]) for r in rows],
                         [("AM","Test"),("Junior","Alias"),("Non assegnati","Pilot345")])
        self.assertEqual(db.one("SELECT license_name FROM current_licenses WHERE steam_id='123'")[0],"PRO")
        e["category_mode"]="none"
        self.assertEqual({r["category"] for r in standings(db,e)["rows"]},{"Open"})

    def test_reset_all_licenses(self):
        from woacc_tracker.core.licenses import reset_sim_licenses
        db = self.db
        for sid in (1,2,3):
            change_license(db,sid,"123","Pilot","assign","PRO")
        change_license(db,2,"234","Other","revoke")
        change_license(db,1,"123","Pilot","restore")
        process_license_notifications(db,1,1,dict(db.one("SELECT * FROM import_sources WHERE id=1")))
        before = db.one("SELECT count(*) FROM laps")[0]
        with patch("pathlib.Path.touch",side_effect=OSError("backup failed")):
            with self.assertRaises(OSError):
                reset_sim_licenses(db,"acc")
        self.assertTrue(db.one("SELECT * FROM current_licenses WHERE sim='acc'"))
        backup = Database(reset_sim_licenses(db,"acc"))
        self.assertTrue(backup.one("SELECT * FROM current_licenses WHERE sim='acc'"))
        self.assertTrue(backup.one("SELECT * FROM license_controls WHERE action='revoke'"))
        for table in ("license_archive","license_changes","license_achievements"):
            self.assertFalse(db.one(f"SELECT * FROM {table} WHERE source_id IN (1,2)"))
        self.assertEqual(db.one("SELECT sim FROM current_licenses")[0],"evo")
        self.assertEqual(db.one("SELECT count(*) FROM laps")[0],before)
        self.assertEqual(db.one("SELECT count(*) FROM sessions")[0],3)

    def test_public_event_lifecycle(self):
        from woacc_tracker.core.prequal import hide_event
        from pathlib import Path
        db = self.db
        db.execute("UPDATE import_sources SET path=? WHERE id=1",(str(Path("1").resolve()),))
        client = create_app(db,{"tracker_mode":"both","default_sim":"acc","sources":[
            {"path":"3","name":"Other","sim":"evo","live_leaderboard_enabled":True},
            {"path":"1","name":"ACC live","sim":"acc","live_leaderboard_enabled":True}]}).test_client()
        def status():
            return client.get("/api/prequal/status?event=1").get_json()
        self.assertFalse(status()["visible"])
        e = dict(self.event,start="2000-01-01",end="2099-01-01")
        save_event(db,e,True)
        first = status()
        page = client.get("/prequal").get_data(as_text=True)
        self.assertIn("Tester",page)
        self.assertIn("/live/leaderboard/1",page)
        self.assertNotIn("/live/leaderboard/0",page)
        self.assertNotIn("webhooks",page)
        self.assertFalse(db.one("SELECT 1 FROM prequal_reports"))
        db.execute("""INSERT INTO sessions(server_id,source_id,file_hash,file_path,session_type,session_datetime,sim)
                   VALUES(1,1,'fresh','','Q','2026-01-04T10:00:00','acc')""")
        self.assertNotEqual(first["version"],status()["version"])
        publish_due(db,"both",print,datetime(2099,1,1))
        db.execute("UPDATE drivers SET display_name='Updated'")
        self.assertIn(b"Tester",client.get("/prequal/1").data)
        hide_event(db,1)
        self.assertFalse(status()["visible"])
        self.assertEqual(client.get("/prequal/1").status_code,404)
        self.assertTrue(db.one("SELECT 1 FROM prequal_reports WHERE final=1"))
        save_event(db,e,True)
        hide_event(db,2)
        self.assertTrue(db.one("SELECT 1 FROM prequal_reports WHERE status='archive' AND event_id=2"))

    def test_web_tabs_only_configured_categories(self):
        event = dict(self.event,start="2000-01-01",end="2099-01-01",category_mode="manual",
                     groups={"Junior":{"123":"JuniorDriver"}},categories=["AM","PRO","Junior"],
                     web_categories={"manual":["AM","Junior"]})
        save_event(self.db,event,True)
        def page(query):
            return self.client.get("/prequal/1?category="+query).get_data(as_text=True)
        for final in (False,True):
            if final:
                publish_due(self.db,"both",print,datetime(2099,1,1))
            html = page("Junior")
            self.assertIn("category=AM",html)
            self.assertIn("category=Junior",html)
            self.assertNotIn("category=PRO",html)
            self.assertNotIn("Senza licenza",html)
            self.assertIn("JuniorDriver",html)
            self.assertNotIn("JuniorDriver",page("PRO"))
        save_event(self.db,dict(event,category_mode="none"),True)
        html = self.client.get("/prequal/2").get_data(as_text=True)
        self.assertNotIn("?category=",html)
        self.assertIn("Tester",html)

    def test_links_follow_scored_laps(self):
        event = dict(self.event,start="2000-01-01",end="2099-01-01")
        save_event(self.db,event,True)
        page = self.client.get("/prequal/1").get_data(as_text=True)
        self.assertIn('data-href="/session/2?entry=2&amp;lap=1#entry-2"',page)
        self.assertIn('href="/session/1?entry=1&amp;lap=2#entry-1"',page)
        event.update(count=1,limit=1)
        save_event(self.db,event,True,1)
        page = self.client.get("/prequal/1").get_data(as_text=True)
        self.assertIn('data-href="/session/1?entry=1&amp;lap=2#entry-1"',page)
        detail = self.client.get("/session/1?entry=1&lap=2").get_data(as_text=True)
        self.assertIn('class="laps-row open" id="laps-1"',detail)
        self.assertIn('outline:2px',detail)

    def test_license_visibility_per_sim(self):
        from woacc_tracker.core.licenses import set_web_licenses_allowed
        source = dict(sim="evo",enabled=True,license_enabled=True)
        client = create_app(self.db,dict(tracker_mode="both",sources=[source])).test_client()

        def visible(expected):
            self.assertEqual(client.get("/licenses").status_code,200 if expected else 404)
            self.assertEqual(client.get("/api/prequal/status").get_json()["licenses"],expected)
            self.assertEqual(b"data-license-link hidden" in client.get("/").data,not expected)

        visible(True)
        set_web_licenses_allowed(self.db,"evo",False)
        visible(False)
        client.get("/select-sim/acc")
        visible(False)
        change_license(self.db,1,"123","Pilot","assign","PRO")
        visible(True)
        set_web_licenses_allowed(self.db,"acc",False)
        visible(False)
        set_web_licenses_allowed(self.db,"acc",True)
        visible(True)
        change_license(self.db,1,"123","Pilot","revoke")
        visible(False)
        client.get("/select-sim/evo")
        visible(False)
        set_web_licenses_allowed(self.db,"evo",True)
        source["enabled"] = False
        visible(False)

    def test_limit(self):
        self.assertEqual(standings(self.db,self.event)["rows"][0]["score"],170000)
        self.event["quota"]="total"
        self.assertIsNone(standings(self.db,self.event)["rows"][0]["score"])
        self.event["count"]=1
        self.assertEqual(standings(self.db,self.event)["rows"][0]["score"],90000)
        with self.assertRaises(ValueError):
            save_event(self.db,dict(self.event,sources=[1,3]),False)

    def test_auto_layout_unlimited(self):
        e = dict(self.event,limit=None,count=1)
        del e["track"],e["layout"]
        save_event(self.db,e,True)
        self.assertEqual(standings(self.db,e)["rows"][0]["score"],75000)
        self.db.execute("UPDATE servers SET track_layout='Mini' WHERE id=2")
        rows = standings(self.db,e)["rows"]
        self.assertEqual([(r["layout"],r["rank"],r["score"]) for r in rows],
                         [("GP",1,90000),("Mini",1,75000)])
        publish_due(self.db,"both",print,datetime(2026,1,3,21))
        page = self.client.get("/prequal/1").get_data(as_text=True)
        self.assertIn("Spa Mini",page)
        self.assertIn("∞",page)

    def test_history(self):
        from types import SimpleNamespace
        from woacc_tracker.competition import Competition
        src = dict(self.db.one("SELECT * FROM import_sources WHERE id=1"))
        process_license_notifications(self.db,1,1,src)
        self.db.execute("UPDATE import_sources SET license_enabled=0")
        ui = SimpleNamespace(db=self.db,app=SimpleNamespace(cfg={"sources":[]}))
        self.assertEqual(list(Competition.sources(ui,True).values()),[1])
        self.assertFalse(Competition.sources(ui,True,"evo"))
        change_license(self.db,1,"123","Pilot","revoke")
        self.assertFalse(self.db.one("SELECT * FROM current_licenses"))
        self.assertFalse(self.db.one("SELECT * FROM import_sources WHERE license_enabled=1"))

    def test_admin(self):
        db = self.db
        change_license(db,1,"123","Pilot","assign","PRO")
        self.assertIn(b"Pilot",self.client.get("/licenses").data)
        self.event["license"]=1
        self.assertEqual(standings(db,self.event)["rows"][0]["category"],"PRO")
        self.event["groups"]={"AM":{"123":"Test"}}
        self.assertEqual(standings(db,self.event)["rows"][0]["category"],"PRO")
        self.event["category_mode"]="manual"
        self.assertEqual(standings(db,self.event)["rows"][0]["category"],"AM")
        src = dict(db.one("SELECT * FROM import_sources WHERE id=1"))
        change_license(db,1,"S123","Pilot","revoke")
        process_license_notifications(db,1,1,src)
        self.assertFalse(db.one("SELECT * FROM current_licenses"))
        change_license(db,1,"123","Pilot","reset")
        process_license_notifications(db,1,1,src)
        self.assertTrue(db.one("SELECT * FROM current_licenses"))

    @patch("woacc_tracker.core.prequal._tracker_url",return_value="https://example.org")
    @patch("woacc_tracker.core.prequal._post_discord",return_value=(True,"ok"))
    def test_schedule(self,post,url):
        save_event(self.db,dict(self.event,hook="https://discord.com/api/webhooks/123/test"),True)
        for day,hour in [(3,19),(3,20),(3,21),(4,20),(5,0),(6,20)]:
            publish_due(self.db,"both",print,datetime(2026,1,day,hour))
        self.assertEqual(post.call_count,3)
        response = self.client.get("/prequal/1")
        self.assertIn(b"Tester",response.data)
        self.assertNotIn(b"S123",response.data)
        self.assertNotIn(b"webhooks",response.data)

