import base64
import gzip
import json
import re
import signal
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from pcm.avdiagram import AvdError, Unit
from pcm.meshctrl import Device, MeshError
from pcm.service import Service, serve
from pcm.store import Store
from pcm import pilot

from pcm import software as sw
from test_inventory import FIXTURE, agent_output
from test_software import winget_output
from test_installers import params_of, reply as pnin_reply
from test_pilot import pilot_params, pilot_script, pnpl_reply


class FakeMesh:
    def __init__(self, devices, fail=None):
        self.devices = devices
        self.fail = fail
        self.commands = []
        self.packages = []
        self.winget_codes = {}
        self.winget_probe = None
        self.event = False
        self.pilot_ops = []
        self.pilot_scripts = []
        self.screen_to_pose = False
        self.cleanup_without_app_list = False
        self.woken = []
        self.messages = []
        self.check_points = [{"nom": "Veille", "ok": True, "constat": "jamais"}]
        self.exit_posed = True
        self.exit_entries = []
        self.exit_acked = []

    def toast(self, device_id, message, title):
        self.messages.append(("toast", device_id, message, title))

    def message_box(self, device_id, message, title, timeout_ms=600_000):
        self.messages.append(("boite", device_id, message, title))
        return "relayée"

    def wake(self, device_id):
        self.woken.append(device_id)
        return "Used 3 device(s) to send wake packets"

    def list_devices(self, group=None):
        if self.fail:
            raise MeshError(self.fail)
        return self.devices

    def upload(self, device_id, local_path, remote_dir, timeout=None):
        self.packages.append(("upload", Path(local_path).name))

    def run_powershell(self, device_id, command, timeout=None):
        self.commands.append(device_id)
        if "$env:PNIN_NONCE='" in command:
            nonce = command.split("$env:PNIN_NONCE='", 1)[1].split("'", 1)[0]
            mode = params_of(command)["mode"]
            self.packages.append((mode, None))
            if mode == "check":
                return pnin_reply(nonce, found=False, free=10**12)
            if mode == "download":
                return pnin_reply(nonce, code=0, size=1234, output="")
            return pnin_reply(nonce, code=3010)
        if "$env:PNPL_NONCE='" in command:
            nonce, params = pilot_params(command)
            self.pilot_ops.append(params)
            self.pilot_scripts.append(pilot_script(command))
            if params["op"] == "releve":
                return pnpl_reply(nonce, op="releve", ok=True, detail="relevé de l'écran posé")
            if params["op"] == "etat":
                return pnpl_reply(nonce, op="etat", ok=True, evenement=self.event, depuis="2026-11-03T09:00:00", cartes=[])
            if params["op"] == "controle":
                return pnpl_reply(nonce, op="controle", ok=True, detail="", points=self.check_points)
            if params["op"] == "diagnostic":
                return pnpl_reply(nonce, op="diagnostic", ok=True, detail="Ethernet 192.168.1.20/24 ; ports : 4/4 joignables", diagnostic={"poste": "PN01", "cartes": []})
            if params["op"] == "evenement" and self.screen_to_pose:
                return pnpl_reply(nonce, op="evenement", ok=True, detail="mode événement actif : écran « Mode événement »", fond_a_poser=True)
            if params["op"] == "nettoyage" and self.cleanup_without_app_list:
                return pnpl_reply(nonce, op="nettoyage", ok=False, partiel=True, detail="profil appliqué : Production, 6 service(s) et 3 tâche(s) coupés, 4 réglages posés, 0 application(s) retirée(s). Applications pas retirées : Windows refuse d'en donner la liste (Accès refusé)")
            if params["op"] == "cle":
                from cryptography.hazmat.primitives.asymmetric import rsa

                self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
                pn = self.rsa.public_key().public_numbers()
                return pnpl_reply(nonce, op="cle", ok=True, n=base64.b64encode(pn.n.to_bytes(256, "big")).decode(), e=base64.b64encode(pn.e.to_bytes(3, "big")).decode())
            if params["op"] == "mot_de_passe":
                return pnpl_reply(nonce, op="mot_de_passe", ok=True, detail="mot de passe de PN 1 changé", points=[{"nom": "Mot de passe", "ok": True, "constat": "PN 1 : accepté par Windows"}])
            if params["op"] == "desinstaller":
                return pnpl_reply(nonce, op="desinstaller", ok=True, detail=f"{params['nom']} désinstallé (Windows Installer)", points=[{"nom": params["nom"], "ok": True, "constat": "retiré de la liste des logiciels de Windows"}])
            if params["op"] == "fond":
                return pnpl_reply(nonce, op="fond", ok=True, detail="fond d'état posé. Session de vannh : affiché sur 1 écran(s)", points=[])
            if params["op"] == "sortie_pose":
                return pnpl_reply(nonce, op="sortie_pose", ok=True, detail="sortie manuelle posée : icône « Sortir du mode événement » sur le Bureau")
            if params["op"] == "sortie_retire":
                return pnpl_reply(nonce, op="sortie_retire", ok=True, detail="sortie manuelle retirée")
            if params["op"] == "sortie_lue":
                return pnpl_reply(nonce, op="sortie_lue", ok=True, evenement=self.event, pose=self.exit_posed, sorties=[e for e in self.exit_entries if e["le"] not in self.exit_acked])
            if params["op"] == "sortie_vue":
                self.exit_acked += params["le"]
                return pnpl_reply(nonce, op="sortie_vue", ok=True, detail="remontée")
            return pnpl_reply(nonce, op=params["op"], ok=True, detail="mode événement actif")
        if "$env:PNWG_NONCE='" in command:
            nonce = command.split("$env:PNWG_NONCE='", 1)[1].split("'", 1)[0]
            pkg = command.split("$env:PNWG_ID='", 1)[1].split("'", 1)[0]
            self.packages.append((pkg, timeout))
            if self.winget_probe is not None:
                return winget_output(nonce, id=pkg, step="probe", code=self.winget_probe)
            code = self.winget_codes.get(pkg, 0)
            return winget_output(nonce, id=pkg, step="install", code=code)
        nonce = command.split("$env:PNINV_NONCE='", 1)[1].split("'", 1)[0]
        return agent_output(FIXTURE, nonce=nonce)


class FakeAvd:
    def __init__(self, tasks=(), units=None, inventory_error=None, expired=False):
        self.queue = list(tasks)
        self.units = units if units is not None else {"PN01": Unit("PN01", None, None, None)}
        self.inventory_error = inventory_error
        self.expired = expired
        self.heartbeats = []
        self.finished = []
        self.controles = []
        self.inventories = []
        self.updates = []
        self.catalogue = None
        self.thumbnails = []

    def create_thumbnail(self, unit_id):
        self.thumbnails.append(("create", unit_id))
        return {"token": "pnv_" + "x" * 43, "url": "https://avd.exemple/api/v1/postes/vignettes"}

    def remove_thumbnail(self, unit_id):
        self.thumbnails.append(("remove", unit_id))
        return True

    def software(self):
        return self.catalogue

    def heartbeat(self, source, devices, limit, tool=None):
        self.heartbeats.append({"source": source, "devices": devices, "limit": limit, **({"tool": tool} if tool else {})})
        taken, self.queue = self.queue[:limit], self.queue[limit:]
        return taken

    def get_secret(self, task_id):
        self.secrets = getattr(self, "secrets", []) + [task_id]
        return "Regie-2026!"

    def finish_task(self, task_id, ok, result, controle=None):
        self.finished.append((task_id, ok, result))
        self.controles.append(controle)
        return not self.expired

    def computers(self):
        return self.units

    def update_unit(self, asset_tag, **fields):
        self.updates.append((asset_tag, fields))

    def set_inventory(self, asset_tag, payload):
        if self.inventory_error:
            raise AvdError(self.inventory_error)
        json.dumps(payload)
        self.inventories.append(asset_tag)


PN01 = Device("node//pn01", "PN01", "Régie", True, "Windows 11 Pro")
PN02 = Device("node//pn02", "pn2", "Régie", False, "Windows 10 Famille")
MAC = Device("node//mac", "MAC01", "Régie", True, "macOS 14")


def task(tag="PN01", action="inventaire", id="t1", params=None):
    return {"id": id, "unit_id": "u1", "asset_tag": tag, "action": action, "params": params or {}}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "pcm.sqlite")
        self.logs = []

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def service(self, mesh, avd, mapping=None, **kw):
        return Service(mesh, avd, self.store, mapping or {}, logger=self.logs.append, **kw)

    def profile(self, ids):
        path = Path(self.tmp.name) / "logiciels.json"
        path.write_text(json.dumps({"logiciels": [{"id": i, "nom": i.split(".")[-1]} for i in ids]}))
        return str(path)

    def test_software_task_installs_profile_then_inventories(self):
        avd = FakeAvd([task(action="logiciels")])
        mesh = FakeMesh([PN01])
        mesh.winget_codes = {"Zoom.Zoom": sw.PACKAGE_IN_USE_BY_APPLICATION}
        svc = self.service(mesh, avd, profile_path=self.profile(["VideoLAN.VLC", "Zoom.Zoom"]))
        self.assertEqual(svc.tick(), 1)
        self.assertEqual(mesh.packages, [("VideoLAN.VLC", sw.PACKAGE_TIMEOUT), ("Zoom.Zoom", sw.PACKAGE_TIMEOUT)])
        self.assertEqual(avd.inventories, ["PN01"])
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertIn("2 logiciels : 1 installé, 1 en échec", result)
        self.assertIn("Zoom (logiciel ouvert", result)
        self.assertIn("Fiche à jour", result)

    def test_winget_that_does_not_start_is_said_once(self):
        folder = Path(self.tmp.name) / "installeurs"
        folder.mkdir()
        (folder / "vmix29.exe").write_bytes(b"x")
        cfg = Path(self.tmp.name) / "installeurs.json"
        cfg.write_text(json.dumps({"installeurs": [{"nom": "vMix", "fichier": "vmix29.exe", "detection": "vMix*"}]}))
        avd = FakeAvd([task(action="logiciels")])
        mesh = FakeMesh([PN01])
        mesh.winget_probe = sw.DLL_NOT_FOUND
        svc = self.service(mesh, avd, profile_path=self.profile(["VideoLAN.VLC", "Zoom.Zoom", "Mozilla.Firefox"]), installers_path=str(cfg), installers_dir=str(folder))
        svc.tick()
        # Un seul essai winget, puis les installeurs du NAS, qui n'en ont pas besoin.
        self.assertEqual([p[0] for p in mesh.packages], ["VideoLAN.VLC", "check", "upload", "install"])
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertTrue(result.startswith("winget ne démarre pas sur le poste (code 0xC0000135, DLL introuvable) : 3 logiciels winget non traités"), result)
        self.assertIn("Autres : 1 logiciel : 1 redémarrage demandé", result)
        self.assertEqual(result.count("0xC0000135"), 1)

    def test_software_task_runs_nas_installers_after_winget(self):
        folder = Path(self.tmp.name) / "installeurs"
        folder.mkdir()
        (folder / "vmix29.exe").write_bytes(b"x")
        cfg = Path(self.tmp.name) / "installeurs.json"
        cfg.write_text(json.dumps({"installeurs": [{"nom": "vMix", "fichier": "vmix29.exe", "detection": "vMix*"}]}))
        avd = FakeAvd([task(action="logiciels")])
        mesh = FakeMesh([PN01])
        svc = self.service(mesh, avd, profile_path=self.profile(["VideoLAN.VLC"]), installers_path=str(cfg), installers_dir=str(folder))
        svc.tick()
        self.assertEqual([p[0] for p in mesh.packages], ["VideoLAN.VLC", "check", "upload", "install"])
        (_, ok, result), = avd.finished
        self.assertTrue(ok)
        self.assertIn("2 logiciels : 1 installé, 1 redémarrage demandé. Redémarrage demandé : vMix", result)

    def test_installers_alone_work_without_winget_profile(self):
        folder = Path(self.tmp.name) / "installeurs"
        folder.mkdir()
        (folder / "a.msi").write_bytes(b"x")
        cfg = Path(self.tmp.name) / "installeurs.json"
        cfg.write_text(json.dumps([{"nom": "ATEM", "fichier": "a.msi", "detection": "Blackmagic ATEM*"}]))
        avd = FakeAvd([task(action="logiciels")])
        mesh = FakeMesh([PN01])
        self.service(mesh, avd, profile_path=str(Path(self.tmp.name) / "absent.json"), installers_path=str(cfg), installers_dir=str(folder)).tick()
        (_, ok, result), = avd.finished
        self.assertTrue(ok)
        self.assertIn("1 logiciel : 1 redémarrage demandé", result)

    def test_avdiagram_catalogue_replaces_the_nas_profile(self):
        avd = FakeAvd([task(action="logiciels")])
        avd.catalogue = [
            {"kind": "winget", "name": "OBS", "id": "OBSProject.OBSStudio"},
            {"kind": "installer", "name": "vMix", "file": "vmix29.exe", "size": 1234, "detection": "vMix*",
             "version": None, "arguments": "/VERYSILENT", "configuration": None, "url": "https://stockage/signe"},
        ]
        mesh = FakeMesh([PN01])
        self.service(mesh, avd, profile_path=self.profile(["VideoLAN.VLC"])).tick()
        self.assertEqual([p[0] for p in mesh.packages], ["OBSProject.OBSStudio", "check", "download", "install"])
        (_, ok, result), = avd.finished
        self.assertTrue(ok)
        self.assertIn("Redémarrage demandé : vMix", result)

    def test_empty_catalogue_keeps_the_nas_profile(self):
        avd = FakeAvd([task(action="logiciels")])
        avd.catalogue = []
        mesh = FakeMesh([PN01])
        self.service(mesh, avd, profile_path=self.profile(["VideoLAN.VLC"])).tick()
        self.assertEqual([p[0] for p in mesh.packages], ["VideoLAN.VLC"])

    def test_software_task_without_profile_fails_clearly(self):
        avd = FakeAvd([task(action="logiciels")])
        mesh = FakeMesh([PN01])
        self.service(mesh, avd, profile_path=str(Path(self.tmp.name) / "absent.json")).tick()
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertIn("Profil de logiciels absent", result)
        self.assertEqual(mesh.commands, [])

    def test_heartbeat_continues_during_a_long_task(self):
        avd = FakeAvd([task(action="logiciels")])
        mesh = FakeMesh([PN01])
        svc = self.service(mesh, avd, profile_path=self.profile(["VideoLAN.VLC"]), pulse_interval=0.01)
        original = mesh.run_powershell

        def slow(*a, **kw):
            threading.Event().wait(0.1)
            return original(*a, **kw)

        mesh.run_powershell = slow
        svc.tick()
        pulses = [b for b in avd.heartbeats if b["limit"] == 0]
        self.assertGreater(len(pulses), 2)
        self.assertEqual(pulses[0]["devices"][0]["asset_tag"], "PN01")

    def test_heartbeat_reports_windows_devices_with_asset_tags(self):
        import os
        from unittest import mock

        mock.patch.dict(os.environ, {"MESHCTRL_URL": ""}).start()
        self.addCleanup(mock.patch.stopall)
        avd = FakeAvd()
        handled = self.service(FakeMesh([PN01, PN02, MAC]), avd, {"PN2": "PN02"}).tick()
        self.assertEqual(handled, 0)
        beat = avd.heartbeats[0]
        self.assertEqual(beat["limit"], 1)
        self.assertEqual(
            beat["devices"],
            [
                {"name": "PN01", "asset_tag": "PN01", "online": True, "os": "Windows 11 Pro", "link": None},
                {"name": "pn2", "asset_tag": "PN02", "online": False, "os": "Windows 10 Famille", "link": None},
            ],
        )

    def test_inventory_task_pushes_and_reports(self):
        avd = FakeAvd([task()])
        mesh = FakeMesh([PN01])
        self.assertEqual(self.service(mesh, avd).tick(), 1)
        self.assertEqual(mesh.commands, ["node//pn01"])
        self.assertEqual(avd.inventories, ["PN01"])
        (task_id, ok, result), = avd.finished
        self.assertEqual(task_id, "t1")
        self.assertTrue(ok, result)
        self.assertIn("logiciels", result)
        self.assertIn("fiche à jour", result)
        self.assertIsNotNone(self.store.latest("PN01"))

    def test_offline_unknown_and_unsupported_tasks_fail_with_a_reason(self):
        cases = [
            (task("PN02"), "hors ligne"),
            (task("PN99"), "aucun agent nommé PN99"),
            (task(action="debloat"), "Action inconnue"),
            (task("PN02", action="logiciels"), "hors ligne"),
            (task(tag=None), "n'existe plus"),
        ]
        for t, expected in cases:
            avd = FakeAvd([t])
            mesh = FakeMesh([PN01, PN02])
            self.service(mesh, avd, {"PN2": "PN02"}).tick()
            (_, ok, result), = avd.finished
            self.assertFalse(ok)
            self.assertIn(expected, result)
            self.assertEqual(mesh.commands, [])

    def test_inventory_not_posted_is_a_failure(self):
        avd = FakeAvd([task()], inventory_error="HTTP 503 : migration 0069")
        self.service(FakeMesh([PN01]), avd).tick()
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertIn("inventaire détaillé non envoyé", result)

    def test_unit_without_record_is_a_failure(self):
        avd = FakeAvd([task()], units={})
        self.service(FakeMesh([PN01]), avd).tick()
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertIn("aucune fiche AVDiagram", result)

    def test_expired_task_is_logged(self):
        avd = FakeAvd([task()], expired=True)
        self.service(FakeMesh([PN01]), avd).tick()
        self.assertIn("ne l'attendait plus", self.logs[-1])

    def test_serve_survives_failures_and_stops(self):
        stop = threading.Event()
        svc = self.service(FakeMesh([], fail="Unable to connect"), FakeAvd())
        calls = []
        original = svc.tick

        def tick():
            calls.append(1)
            if len(calls) == 3:
                stop.set()
            return original()

        svc.tick = tick
        thread = threading.Thread(target=serve, args=(svc, 0.01, stop))
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(calls), 3)
        # Une même panne n'est écrite qu'une fois.
        self.assertEqual(sum("battement en échec" in line for line in self.logs), 1)
        self.assertEqual(self.logs[-1], "service arrêté")

    def test_serve_chains_tasks_without_waiting(self):
        stop = threading.Event()
        avd = FakeAvd([task(id="t1"), task(id="t2")])
        svc = self.service(FakeMesh([PN01]), avd)
        original = svc.tick

        def tick():
            handled = original()
            if not handled:
                stop.set()
            return handled

        svc.tick = tick
        # Dans le fil principal : la base SQLite n'est lisible que depuis le
        # fil qui l'a ouverte, comme dans le conteneur.
        saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            serve(svc, 60, stop)
        finally:
            for sig, handler in saved.items():
                signal.signal(sig, handler)
        self.assertEqual([f[0] for f in avd.finished], ["t1", "t2"])
        self.assertNotIn("erreur inattendue", " ".join(self.logs))

    # --- pilotage ---

    def test_heartbeat_carries_meshcentral_link(self):
        import os
        from unittest import mock

        avd = FakeAvd()
        with mock.patch.dict(os.environ, {"MESHCTRL_URL": "wss://meshcentral.pointe-noire.com"}):
            self.service(FakeMesh([PN01]), avd).tick()
        self.assertEqual(avd.heartbeats[0]["devices"][0]["link"], "https://meshcentral.pointe-noire.com/?gotonode=pn01&viewmode=11")

    def test_wake_runs_on_offline_device_only(self):
        mesh = FakeMesh([PN01, PN02])
        avd = FakeAvd([
            {**task(tag="PN02", action="alimentation", id="w2"), "params": {"mode": "reveiller"}},
            {**task(tag="PN01", action="alimentation", id="w1"), "params": {"mode": "reveiller"}},
        ])
        svc = self.service(mesh, avd, mapping={"PN2": "PN02"})
        svc.tick()
        svc.tick()
        self.assertEqual(mesh.woken, ["node//pn02"])
        self.assertTrue(avd.finished[0][1])
        self.assertIn("Wake-on-LAN envoyé", avd.finished[0][2])
        self.assertIn("déjà allumé", avd.finished[1][2])

    def test_software_refused_in_event_mode(self):
        mesh = FakeMesh([PN01])
        mesh.event = True
        avd = FakeAvd([task(action="logiciels")])
        self.service(mesh, avd, profile_path=self.profile(["VideoLAN.VLC"])).tick()
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertIn("mode événement", result)
        self.assertEqual(mesh.packages, [])

    def test_event_mode_task(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([{**task(action="mode_evenement"), "params": {"actif": True}}])
        self.service(mesh, avd).tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["evenement", "sortie_pose", "controle"])
        self.assertEqual(mesh.pilot_ops[2], {"op": "controle", "quoi": "evenement", "actif": True})
        self.assertEqual(avd.finished[0][1:], (True, "Mode événement actif. Sortie manuelle posée : icône « Sortir du mode événement » sur le Bureau"))
        self.assertEqual(avd.controles[0], {"etat": "verifie", "points": [{"nom": "Veille", "ok": True, "constat": "jamais"}]})

    def test_event_mode_poses_the_screen_state_when_missing(self):
        """L'écran dit « MODE ÉVÉNEMENT » : sans fond d'état, le relais le pose avant le contrôle."""
        mesh = FakeMesh([PN01])
        mesh.screen_to_pose = True
        avd = FakeAvd([{**task(action="mode_evenement"), "params": {"actif": True}}])
        self.service(mesh, avd).tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["evenement", "releve", "fond", "sortie_pose", "controle"])
        self.assertEqual((mesh.pilot_ops[2]["actif"], mesh.pilot_ops[2]["reference"]), (True, "PN01"))
        (_, ok, result), = avd.finished
        self.assertTrue(ok)
        self.assertEqual(result, "Mode événement actif : écran « Mode événement ». État de l'écran posé pour l'événement : fond d'état posé. Session de vannh : affiché sur 1 écran(s). Sortie manuelle posée : icône « Sortir du mode événement » sur le Bureau")

    def test_event_mode_not_applied_in_windows_fails(self):
        mesh = FakeMesh([PN01])
        mesh.check_points = [{"nom": "Notifications", "ok": False, "constat": "vannh : réglé, mais Windows affiche encore les notifications"}]
        avd = FakeAvd([{**task(action="mode_evenement"), "params": {"actif": True}}])
        self.service(mesh, avd).tick()
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertEqual(result, "Mode événement actif. Sortie manuelle posée : icône « Sortir du mode événement » sur le Bureau. Pas appliqué dans Windows. Notifications : vannh : réglé, mais Windows affiche encore les notifications")
        self.assertEqual(avd.controles[0]["etat"], "pas_applique")
        self.assertIn("contrôle pas_applique", self.logs[-1])

    def test_cleanup_without_the_app_list_fails_but_is_checked(self):
        """Windows refuse la liste des applications : la tâche échoue, et le
        contrôle dit quand même à AVDiagram que le poste est allégé."""
        mesh = FakeMesh([PN01])
        mesh.cleanup_without_app_list = True
        avd = FakeAvd([{**task(action="nettoyage"), "params": {"actif": True, "applications": True}}])
        self.service(mesh, avd).tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["nettoyage", "controle"])
        (_, ok, result), = avd.finished
        self.assertFalse(ok)
        self.assertIn("Applications pas retirées : Windows refuse d'en donner la liste", result)
        self.assertEqual(avd.controles[0]["etat"], "verifie")

    def test_cleanup_and_probe_are_checked_and_others_are_not(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([
            {**task(action="nettoyage", id="n1"), "params": {"actif": False}},
            {**task(action="message", id="m1"), "params": {"texte": "Pause"}},
        ])
        svc = self.service(mesh, avd)
        svc.tick()
        svc.tick()
        # Le message ne lit que l'état du mode événement : pas de contrôle.
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["nettoyage", "controle", "etat"])
        self.assertEqual(mesh.pilot_ops[1], {"op": "controle", "quoi": "nettoyage", "actif": False})
        self.assertEqual([c and c["etat"] for c in avd.controles], ["verifie", None])

    def test_wallpaper_task_sends_installer_with_reference(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([{**task(action="fond", id="f1"), "params": {"actif": True}}, {**task(action="fond", id="f2"), "params": {"actif": False}}])
        svc = self.service(mesh, avd)
        svc.tick()
        svc.tick()
        releve, posee, retiree = mesh.pilot_ops
        self.assertEqual(releve, {"op": "releve"})
        self.assertEqual((posee["op"], posee["actif"], posee["reference"]), ("fond", True, "PN01"))
        self.assertIn(pilot.SURVEY_SCRIPT.read_text(encoding="utf-8"), mesh.pilot_scripts[0])
        self.assertIn(pilot.WALLPAPER_SCRIPT.read_text(encoding="utf-8"), mesh.pilot_scripts[1])
        self.assertEqual(retiree, {"op": "fond", "actif": False})
        self.assertTrue(avd.finished[0][1] and avd.finished[1][1])

    def test_thumbnail_task_sends_token_to_the_installer_only(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([{**task(action="vignette", id="v1"), "params": {"actif": True}}, {**task(action="vignette", id="v2"), "params": {"actif": False}}])
        svc = self.service(mesh, avd)
        svc.tick()
        svc.tick()
        posee, retiree = mesh.pilot_ops
        self.assertEqual((posee["op"], posee["actif"], posee["jeton"]), ("vignette", True, "pnv_" + "x" * 43))
        self.assertEqual(gzip.decompress(base64.b64decode(posee["script"])), pilot.THUMBNAIL_SCRIPT.read_bytes())
        self.assertEqual(retiree, {"op": "vignette", "actif": False})
        self.assertEqual(avd.thumbnails, [("create", "u1"), ("remove", "u1")])
        self.assertTrue(avd.finished[0][1] and avd.finished[1][1])
        self.assertNotIn("pnv_", " ".join(self.logs))

    def test_message_is_refused_in_event_mode_unless_forced(self):
        mesh = FakeMesh([PN01])
        mesh.event = True
        avd = FakeAvd([
            {**task(action="message", id="m1"), "params": {"texte": "Appelez la régie", "genre": "toast", "forcer": False}},
            {**task(action="message", id="m2"), "params": {"texte": "-- urgent", "titre": "Régie", "genre": "boite", "forcer": True}},
            {**task(action="message", id="m3"), "params": {"texte": "x" * 501, "forcer": True}},
        ])
        svc = self.service(mesh, avd)
        for _ in range(3):
            svc.tick()
        self.assertFalse(avd.finished[0][1])
        self.assertIn("mode événement", avd.finished[0][2])
        self.assertEqual(mesh.messages, [("boite", "node//pn01", "-- urgent", "Régie")])
        self.assertTrue(avd.finished[1][1])
        self.assertFalse(avd.finished[2][1])

    def test_password_is_read_late_and_never_logged(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([{**task(action="mot_de_passe", id="p1"), "params": {"compte": "", "auto": True, "secret_id": "s1"}}])
        svc = self.service(mesh, avd)
        svc.tick()
        self.assertEqual(avd.secrets, ["p1"])
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["cle", "mot_de_passe"])
        self.assertTrue(avd.finished[0][1])
        self.assertEqual(avd.controles[0]["etat"], "verifie")
        self.assertNotIn("Regie-2026!", " ".join(self.logs) + json.dumps(mesh.pilot_ops) + json.dumps(avd.finished))

    def test_uninstall_one_software_then_inventory(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([{**task(action="desinstallation", id="d1"), "params": {"nom": "VLC media player", "version": "3.0.21"}}])
        svc = self.service(mesh, avd)
        svc.tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["etat", "desinstaller"])
        self.assertEqual(mesh.pilot_ops[1], {"op": "desinstaller", "nom": "VLC media player", "version": "3.0.21"})
        self.assertIn("function Remove-Logiciel", mesh.pilot_scripts[1])
        self.assertTrue(avd.finished[0][1])
        self.assertIn("VLC media player désinstallé", avd.finished[0][2])
        self.assertIn("Fiche à jour", avd.finished[0][2])
        self.assertEqual(avd.controles[0]["etat"], "verifie")
        self.assertEqual(len(avd.inventories), 1)

    def test_uninstall_refused_in_event_mode(self):
        mesh = FakeMesh([PN01])
        mesh.event = True
        avd = FakeAvd([{**task(action="desinstallation", id="d1"), "params": {"nom": "Zoom Workplace"}}])
        svc = self.service(mesh, avd)
        svc.tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["etat"])
        self.assertFalse(avd.finished[0][1])
        self.assertIn("mode événement", avd.finished[0][2])

    def test_message_toast_outside_event_mode(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([{**task(action="message", id="m1"), "params": {"texte": "Pause de 10 minutes"}}])
        svc = self.service(mesh, avd)
        svc.tick()
        self.assertEqual(mesh.messages, [("toast", "node//pn01", "Pause de 10 minutes", "Régie Pointe Noire")])
        self.assertTrue(avd.finished[0][1])

    def test_local_exit_is_reported_once_then_read_every_30_minutes(self):
        """Sortie faite sur le PC, relais hors ligne : à son retour, le relais
        relit le journal du PC, la remonte à AVDiagram et la note vue."""
        mesh = FakeMesh([PN01])
        mesh.exit_entries = [{"le": "2026-12-03T18:02:11+01:00", "compte": "PN01\\regie", "ok": True, "detail": "poste rendu à la normale"}]
        avd = FakeAvd()
        avd.exits = []
        avd.report_exit = lambda tag, entry: avd.exits.append((tag, entry)) or {"recorded": True}
        now = [datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)]
        svc = self.service(mesh, avd, clock=lambda: now[0])
        svc.tick()
        self.assertEqual(avd.exits, [("PN01", mesh.exit_entries[0])])
        self.assertEqual(mesh.exit_acked, ["2026-12-03T18:02:11+01:00"])
        self.assertIn("sortie manuelle PN01 du 2026-12-03T18:02:11+01:00 (PN01\\regie) remontée : faite", "\n".join(self.logs))
        # Pas avant 30 minutes, et rien à remonter deux fois.
        now[0] += timedelta(minutes=10)
        svc.tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["sortie_lue", "sortie_vue"])
        now[0] += timedelta(minutes=25)
        svc.tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["sortie_lue", "sortie_vue", "sortie_lue"])
        self.assertEqual(len(avd.exits), 1)

    def test_local_exit_read_again_when_meshcentral_returns_and_posed_when_missing(self):
        mesh = FakeMesh([PN01])
        mesh.event, mesh.exit_posed = True, False
        avd = FakeAvd()
        avd.report_exit = lambda tag, entry: {"recorded": True}
        now = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
        svc = self.service(mesh, avd, clock=lambda: now)
        svc.tick()
        # Mode posé avant l'icône : le relais la pose au passage.
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["sortie_lue", "sortie_pose"])
        mesh.fail = "MeshCentral injoignable"
        with self.assertRaises(MeshError):
            svc.tick()
        mesh.fail, mesh.exit_posed = None, True
        svc.tick()
        self.assertEqual([o["op"] for o in mesh.pilot_ops], ["sortie_lue", "sortie_pose", "sortie_lue"])

    def test_event_mode_parts(self):
        mesh = FakeMesh([PN01])
        avd = FakeAvd([
            {**task(action="mode_evenement", id="e1"), "params": {"actif": True, "parties": ["notifications", "conseils", "notifications"]}},
            {**task(action="mode_evenement", id="e2"), "params": {"actif": True, "parties": ["registre"]}},
        ])
        svc = self.service(mesh, avd)
        svc.tick()
        svc.tick()
        self.assertEqual(mesh.pilot_ops[0]["parties"], ["notifications", "conseils"])
        # Le contrôle relit les mêmes parties ; la tâche refusée ne part pas.
        self.assertEqual(mesh.pilot_ops[2]["parties"], ["notifications", "conseils"])
        self.assertEqual(len(mesh.pilot_ops), 3)
        self.assertFalse(avd.finished[1][1])
        self.assertIn("parties", avd.finished[1][2])


if __name__ == "__main__":
    unittest.main()


class ToolUpdateTests(unittest.TestCase):
    """Le bouton « Mettre à jour l'outil » de la page Postes (0078)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "pcm.sqlite")
        self.logs = []
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def service(self, avd):
        svc = Service(FakeMesh([PN01]), avd, self.store, {}, logger=self.logs.append)
        svc.data_dir = str(self.data)
        return svc

    def test_request_is_relayed_once_and_reported(self):
        avd = FakeAvd()
        avd.update_requested_at = "2026-11-04T03:10:00.000Z"
        svc = self.service(avd)
        svc.tick()
        self.assertEqual((self.data / "maj-demandee").read_text().strip(), "2026-11-04T03:10:00.000Z")
        # Le NAS applique la demande et efface le fichier ; le service redémarré ne la relaie pas deux fois.
        (self.data / "maj-demandee").unlink()
        (self.data / "maj-nas.log").write_text("2026-11-04 03:12:01 mise à jour à la demande de la page Postes : déjà à jour\n")
        svc2 = self.service(avd)
        svc2.tick()
        self.assertFalse((self.data / "maj-demandee").exists())
        nas = avd.heartbeats[-1]["tool"]["nas"]
        self.assertEqual(nas["relayed"], "2026-11-04T03:10:00.000Z")
        self.assertFalse(nas["pending"])
        self.assertIn("déjà à jour", nas["last"])
        self.assertEqual(len([l for l in self.logs if "relayée au NAS" in l]), 1)

    def test_pending_request_is_reported_on_next_beat(self):
        avd = FakeAvd()
        avd.update_requested_at = "2026-11-04T03:10:00.000Z"
        svc = self.service(avd)
        svc.tick()
        svc.tick()
        nas = avd.heartbeats[-1]["tool"]["nas"]
        self.assertTrue(nas["pending"])
        self.assertEqual(nas["relayed"], "2026-11-04T03:10:00.000Z")
        self.assertIsNone(nas["last"])

    def test_older_avdiagram_sends_nothing_to_relay(self):
        avd = FakeAvd()
        svc = self.service(avd)
        svc.tick()
        self.assertFalse((self.data / "maj-demandee").exists())
        self.assertEqual(avd.heartbeats[0]["tool"]["nas"]["version"], "dev")

    def test_beat_lists_known_actions(self):
        avd = FakeAvd()
        svc = self.service(avd)
        svc.tick()
        actions = avd.heartbeats[0]["tool"]["actions"]
        self.assertIn("vignette", actions)
        self.assertIn("message", actions)
        self.assertEqual(len(actions), len(set(actions)))


class MeshDownTests(unittest.TestCase):
    """MeshCentral injoignable : AVDiagram reçoit l'erreur (alerte du parc, 0079)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "pcm.sqlite")

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_mesh_error_is_reported_then_cleared(self):
        avd = FakeAvd()
        mesh = FakeMesh([PN01], fail="connect ECONNREFUSED")
        svc = Service(mesh, avd, self.store, {}, logger=lambda m: None)
        svc.data_dir = self.tmp.name
        with self.assertRaises(MeshError):
            svc.tick()
        beat = avd.heartbeats[-1]
        self.assertIsNone(beat["devices"])
        self.assertEqual(beat["limit"], 0)
        self.assertIn("ECONNREFUSED", beat["tool"]["mesh_error"])
        mesh.fail = None
        svc.tick()
        self.assertNotIn("mesh_error", avd.heartbeats[-1]["tool"])


class DiagnosticTests(unittest.TestCase):
    """Le diagnostic réseau (0080) : le résumé dans la tâche, le détail à part."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "pcm.sqlite")

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_diagnostic_posts_details_and_filters_targets(self):
        avd = FakeAvd([task(action="diagnostic", params={"debit": True, "scan": True, "cibles": [{"hote": "srt.exemple.fr", "port": 9000}, {"hote": "bad host;rm", "port": 1}]})])
        avd.diagnostics = []
        avd.post_diagnostic = lambda task_id, unit_id, data: avd.diagnostics.append((task_id, data))
        mesh = FakeMesh([PN01])
        svc = Service(mesh, avd, self.store, {}, logger=lambda m: None)
        svc.data_dir = self.tmp.name
        svc.tick()
        op = mesh.pilot_ops[-1]
        self.assertEqual(op["op"], "diagnostic")
        self.assertTrue(op["debit"] and op["scan"])
        self.assertEqual(op["cibles"], [{"hote": "srt.exemple.fr", "port": 9000}])
        (_, ok, result), = avd.finished
        self.assertTrue(ok)
        self.assertIn("ports : 4/4", result)
        self.assertEqual(avd.diagnostics[0][1]["poste"], "PN01")


class ReposeAvd(FakeAvd):
    def __init__(self, *a, refus=0, **kw):
        super().__init__(*a, **kw)
        self.reposes = []
        self.refus = refus

    def request_reposes(self, action, asset_tags):
        self.reposes.append((action, list(asset_tags)))
        if self.refus:
            self.refus -= 1
            raise AvdError("action inconnue", 400)
        return {"requested": 1, "busy": 0, "unknown": []}


class ReposeTests(unittest.TestCase):
    """PN09, 2026-11-05 : après la mise à jour du relais, l'ancien écran restait
    tant qu'on ne retirait pas puis remettait l'état à l'écran."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "pcm.sqlite")
        self.logs = []
        self.now = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def service(self, avd):
        return Service(FakeMesh([PN01, PN02]), avd, self.store, {"PN2": "PN02"}, logger=self.logs.append, clock=lambda: self.now)

    def test_asks_once_per_version_for_screen_wall_and_probe(self):
        avd = ReposeAvd()
        svc = self.service(avd)
        svc.tick()
        # Postes éteints compris : AVDiagram les fait attendre.
        self.assertEqual(avd.reposes, [("fond", ["PN01", "PN02"]), ("vignette", ["PN01", "PN02"]), ("supervision", ["PN01", "PN02"])])
        svc.tick()
        self.service(avd).tick()
        self.assertEqual(len(avd.reposes), 3, "une seule demande par version, même après un redémarrage")

    def test_new_version_asks_again(self):
        avd = ReposeAvd()
        self.service(avd).tick()
        with mock.patch.object(pilot, "posed_versions", return_value={**pilot.posed_versions(), "fond": "autre"}):
            self.service(avd).tick()
        self.assertEqual([a for a, _ in avd.reposes], ["fond", "vignette", "supervision", "fond"])

    def test_refusal_is_retried_after_an_hour(self):
        avd = ReposeAvd(refus=2)
        svc = self.service(avd)
        svc.tick()
        svc.tick()
        self.assertEqual(len(avd.reposes), 3)
        self.assertTrue(any("repose fond" in l and "impossible" in l for l in self.logs))
        self.now += timedelta(hours=1, minutes=1)
        svc.tick()
        self.assertEqual([a for a, _ in avd.reposes], ["fond", "vignette", "supervision", "fond", "vignette"])
        svc.tick()
        self.assertEqual(len(avd.reposes), 5)

    def test_versions_follow_script_contents(self):
        v = pilot.posed_versions()
        self.assertEqual(set(v), {"fond", "vignette", "supervision"})
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{12}", x) for x in v.values()))
        self.assertIn(pilot.SURVEY_SCRIPT, pilot.POSED["fond"])


class BootAvd(FakeAvd):
    def __init__(self, *a, refus=False, **kw):
        super().__init__(*a, **kw)
        self.requests = []
        self.refus = refus

    def request_tasks(self, action, asset_tags, params=None):
        self.requests.append((action, list(asset_tags), params))
        if self.refus:
            raise AvdError("injoignable")
        return {"requested": len(asset_tags), "busy": 0, "unknown": []}


class BootInventoryTests(unittest.TestCase):
    """Inventaire à chaque allumage (santé des disques, batterie, licences)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "pcm.sqlite")
        self.logs = []
        self.now = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
        self.pn02 = Device("node//pn02", "pn2", "Régie", False, "Windows 10 Famille")
        self.mesh = FakeMesh([PN01, self.pn02])

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def service(self, avd):
        return Service(self.mesh, avd, self.store, {"PN2": "PN02"}, logger=self.logs.append, clock=lambda: self.now)

    def power(self, online):
        self.mesh.devices = [PN01, Device("node//pn02", "pn2", "Régie", online, "Windows 10 Famille")]

    def test_only_a_poste_that_comes_online(self):
        avd = BootAvd()
        svc = self.service(avd)
        svc.tick()
        self.assertEqual(avd.requests, [], "le démarrage du relais ne relève pas tout le parc")
        self.power(True)
        svc.tick()
        self.assertEqual(avd.requests, [("inventaire", ["PN02"], {"planifie": True, "allumage": True})])
        svc.tick()
        self.assertEqual(len(avd.requests), 1)

    def test_flapping_poste_relevé_once_per_two_hours(self):
        avd = BootAvd()
        svc = self.service(avd)
        svc.tick()
        for _ in range(3):
            self.power(True)
            svc.tick()
            self.power(False)
            svc.tick()
            self.now += timedelta(minutes=20)
        self.assertEqual(len(avd.requests), 1)
        self.now += timedelta(hours=2)
        self.power(True)
        svc.tick()
        self.assertEqual(len(avd.requests), 2)

    def test_refusal_logged_and_retried_at_next_boot(self):
        avd = BootAvd(refus=True)
        svc = self.service(avd)
        svc.tick()
        self.power(True)
        svc.tick()
        self.assertTrue(any("allumage" in l and "impossible" in l for l in self.logs))
        avd.refus = False
        self.power(False)
        svc.tick()
        self.power(True)
        svc.tick()
        self.assertEqual(len(avd.requests), 2)

    def test_scheduled_inventory_skipped_in_event_mode(self):
        avd = FakeAvd([task(params={"planifie": True, "allumage": True})])
        mesh = FakeMesh([PN01])
        mesh.event = True
        Service(mesh, avd, self.store, {}, logger=self.logs.append).tick()
        (_, ok, result), = avd.finished
        self.assertTrue(ok)
        self.assertIn("Ignoré : mode événement", result)
        self.assertEqual(avd.inventories, [])

    def test_clicked_inventory_runs_in_event_mode(self):
        avd = FakeAvd([task()])
        mesh = FakeMesh([PN01])
        mesh.event = True
        Service(mesh, avd, self.store, {}, logger=self.logs.append).tick()
        self.assertEqual(avd.inventories, ["PN01"])
