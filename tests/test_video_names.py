"""The stop-video title gate's name forms (engine/videorules.py), with the titles the Kardamyli tour met on
2026-11-21: three real videos of the Patrick Leigh Fermor House were refused; the Mani-wide videos, the other
castles of the Peloponnese and Santorini's Pyrgos were rightly refused and must stay out. No network.

    .venv\\Scripts\\python -m unittest tests.test_video_names -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import stopvideos as SV  # noqa: E402
from engine import videorules as VR  # noqa: E402

KARDAMYLI = {"name": "Kardamyli", "lat": 36.888381, "lon": 22.2323753}
THALAMES = {"name": "Thalames", "lat": 36.785023, "lon": 22.3296036}


def item(title):
    return {"snippet": {"title": title, "description": ""}, "status": {"embeddable": True, "privacyStatus": "public"},
            "contentDetails": {"duration": "PT8M"}}


def gate_for(stop, title):
    names = VR.stop_names(stop["title"], [stop["titleOriginal"]] if stop.get("titleOriginal") else [])
    owners = [o for n in (stop["title"], stop.get("titleOriginal") or "") for o in VR.owner_forms(n)]
    towns = [e["name"] for e in (KARDAMYLI, THALAMES)
             if VR.distance_km(e["lat"], e["lon"], stop["lat"], stop["lon"]) <= SV.TOWN_KM]
    return VR.gate(item(title), names, owners, towns)


FERMOR = {"title": "Patrick Leigh Fermor House Benaki Museum", "titleOriginal": "Οικία Patrick Leigh Fermor Μουσείο Μπενάκη",
          "lat": 36.878574, "lon": 22.240232}
LEUKTRON = {"title": "Leuktron Castle", "lat": 36.8428, "lon": 22.265}
FOLKLORE = {"title": "Mani Folklore Collection", "titleOriginal": "Λαογραφική Συλλογή Μάνης", "lat": 36.805579, "lon": 22.318372}
MOURTZINOS = {"title": "Mourtzinos Tower", "titleOriginal": "Πύργος Μούρτζινου", "lat": 36.891238, "lon": 22.234681}


class Forms(unittest.TestCase):
    def test_name_forms(self):
        self.assertEqual(VR.name_forms("Patrick Leigh Fermor House Benaki Museum"),
                         ["patrick leigh fermor house", "leigh fermor house"])
        self.assertEqual(VR.name_forms("Leuktron Castle"), [])
        self.assertEqual(VR.name_forms("Mani Folklore Collection"), [])       # no shorter form identifies it
        self.assertEqual(VR.name_forms("Castle Museum"), [])                  # generic only: never

    def test_owner_forms(self):
        self.assertEqual(VR.owner_forms("Patrick Leigh Fermor House Benaki Museum"), ["patrick leigh fermor", "leigh fermor"])
        self.assertEqual(VR.owner_forms("Amos Fuller's Harbor Road House"), ["amos fuller"])
        self.assertEqual(VR.owner_forms("Mourtzinos Tower"), [])              # a tower is not a personal place
        self.assertEqual(VR.owner_forms("Fermor House"), [])                  # one word is too little

    def test_generic_names_dropped(self):
        self.assertEqual(VR.stop_names("Castle"), [])
        self.assertEqual(VR.stop_names("The Museum"), [])
        self.assertIn("leuktron castle", VR.stop_names("Leuktron Castle"))

    def test_punctuation_and_possessive(self):
        self.assertTrue(VR.title_names("PATRCK  LEIGH FERMOR HOUSE-BENAKI MUSEUM", ["leigh fermor house"]))
        self.assertTrue(VR.title_names("Patrick and Joan Leigh Fermor ‘s House in Kardamyli, Mani", ["leigh fermor house"]))
        self.assertTrue(VR.title_names("Leigh Fermor's House", ["leigh fermor house"]))


class Gate(unittest.TestCase):
    def test_the_three_fermor_videos_pass(self):
        for title in ("Patrick and Joan Leigh Fermor ‘s House in Kardamyli, Mani",    # TSCTtCUXrd8 (thapost)
                      "PATRCK  LEIGH FERMOR HOUSE-BENAKI MUSEUM",                     # HEI0FJ9X_dg
                      "Mani, Kardamili: The legacy of Patrick Leigh Fermor"):         # 35tMcXTm6j4
            self.assertIsNone(gate_for(FERMOR, title), title)

    def test_owner_needs_the_town(self):
        self.assertEqual(gate_for(FERMOR, "The legacy of Patrick Leigh Fermor"), "title does not name the place")
        self.assertEqual(gate_for(FERMOR, "Kardamyli harbour at sunset"), "title does not name the place")
        far = {**FERMOR, "lat": 37.5, "lon": 22.9}                            # no tour end within 5 km
        self.assertEqual(gate_for(far, "Mani, Kardamili: The legacy of Patrick Leigh Fermor"), "title does not name the place")

    def test_rightly_refused_stay_out(self):
        for title in ("The Best-Preserved Medieval Castle in Greece",
                      "Mystras - Hilltop Fortress in the Heart of the Peloponnese, Greece | Treasures of the World | wocomoTRAVEL",
                      "Castle of Villehardouin, Mystras, Sparta, Peloponnese, Greece, Europe",
                      "Secrets of the Peloponnese: The Ruins That Shaped Ancient Greece",
                      "ACROCORINTH | Could This Be Greece’s Most Breathtaking Castle?",
                      "Castle of Patras, Achaia, Peloponnese, Greece, Europe",
                      "Castle Of Pylos (Niokastro) – Messinia | Greece [4K]"):
            self.assertEqual(gate_for(LEUKTRON, title), "title does not name the place", title)
        for title in ("Mani Peninsula of Greece: Where History & Myth Converge",
                      "Peloponnese, Greece: Rugged Mani Peninsula - Rick Steves’ Europe Travel Guide - Travel Bite",
                      "Μνήμες της Μάνης | Istorima"):
            self.assertEqual(gate_for(FOLKLORE, title), "title does not name the place", title)
        for title in ("Pyrgos Village Walk | Santorini", "Pyrgos in Santorini, Greece - What To Do, Where to Stay and Eat"):
            self.assertEqual(gate_for(MOURTZINOS, title), "title does not name the place", title)

    def test_kept_ones_still_pass(self):
        self.assertIsNone(gate_for(MOURTZINOS, "ΠΥΡΓΟΣ ΜΟΥΡΤΖΙΝΟΥ ΞΕΝΑΓΗΣΗ- MOURTZINOS TOWER TOUR hlias mpr photography"))
        self.assertIsNone(gate_for(MOURTZINOS, "Πύργος Μούρτζινου Παλαιά Καρδαμύλη  Εντυπωσιακό αμυντικό συγκρότημα"))

    def test_ends_of(self):
        self.assertEqual(SV.ends_of([{"displayName": "Kardamyli, Municipal Unit of Lefktro, Greece", "lat": 1, "lon": 2},
                                     None, {"text": "x"}]),
                         [{"name": "Kardamyli", "lat": 1.0, "lon": 2.0}])


if __name__ == "__main__":
    unittest.main()
