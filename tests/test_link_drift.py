# Licensed under the European Union Public Licence (EUPL), Version 1.2.
"""Run synthetic drift cases using the native command-line engine."""
import csv
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
CASE = HERE / "verification/cases/collisions_ship_object/measure_engine_repair_function"
CLI = Path(os.environ.get("SAMSON_CLI", HERE.parent / "build/install/dev/bin/Release/SamsonCLI.exe"))
CSV_TOL = 1e-5  # The CSV writer prints six significant digits.


class LinkDriftTest(unittest.TestCase):
    def simulate(self, *, current=0, tide=0, following=1, target=3.405, repair=True,
                 sigma=16, passages=1000, second_offset=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("Area", "Traffic", "ModelData", "Measures", "Causation"):
                shutil.copytree(CASE / name, root / name)
            for name in ("config.yaml", "actions.txt"):
                shutil.copyfile(CASE / name, root / name)

            def read(name):
                with (root / name).open(newline="") as stream:
                    return list(csv.reader(stream))[1:]

            def replace(name, rows):
                path = root / name
                header = path.read_text().splitlines()[0]
                with path.open("w", newline="") as stream:
                    stream.write(header + "\n")
                    csv.writer(stream).writerows(rows)

            # Move only the two endpoints of the north-south target line.
            vertices = read("Area/vertices.csv")
            for vertex in vertices:
                if vertex[0] in ("3", "4"):
                    vertex[2] = target
            replace("Area/vertices.csv", vertices)
            replace("Area/current.csv", [(0, "CT0", current, 0, 1)])
            replace("Area/tide.csv", [(0, "TT0", tide, math.tau / (12 * 3600), 0)])
            # Narrow sectors about east and west. East straddles zero.
            width = 0.001
            replace("Area/winddirection.csv", [
                (0, "WST00WDT00", 0, following), (1, "WST00WDT00", width, 0),
                (2, "WST00WDT00", math.pi - width, 1 - following),
                (3, "WST00WDT00", math.pi + width, 0),
                (4, "WST00WDT00", math.tau - width, following),
            ])
            traffic = [["SLD0", passages, "", 0, sigma]]
            if second_offset is not None:
                for name in ("Traffic/shipcategories.csv", "Causation/causationfactors.csv"):
                    rows = read(name)
                    replace(name, rows + [["SCAT2", *rows[0][1:]]])
                links = "Traffic/shiplinks.csv"
                replace(links, read(links) + [["SL1", "SCAT2", "L0", "SLD1"]])
                traffic.append(["SLD1", 300, "", second_offset, 20])
            replace("ModelData/shiplinkdata.csv", traffic)
            if not repair:
                config = root / "Measures/config.yaml"
                config.write_text(config.read_text().replace('engineRepair: "True"', 'engineRepair: "False"'))

            subprocess.run([str(CLI.resolve()), "--config-yaml", "config.yaml", "--actions", "actions.txt"],
                           cwd=root, check=True, timeout=30)
            with (root / "Results/linkobject.csv").open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), len(traffic))
            return {r["trafficUID"]: tuple(float(r[k]) for k in
                    ("driftExposure", "driftEvents", "driftCollisions")) for r in rows}

    def test_strong_current_uses_each_arrival_time(self):
        # A 1 m/s eastward current carries both solutions east. The fixture
        # contributes about 0.64 m/s of wind and wave drift in either direction.
        def unrepaired(speed):
            hours = 5364 / speed / 3600
            return 1 / (1 + 1.5 * (hours - 0.25))

        def fraction(following):
            _, events, contacts = self.simulate(current=1, following=following)["SL0"]
            self.assertGreater(events, 0)
            return contacts / events

        fast, slow, mixed = fraction(1), fraction(0), fraction(0.7)
        # Allow for direction binning in the nominal arrival times.
        self.assertAlmostEqual(fast, unrepaired(1 + 0.64), delta=0.01)
        self.assertAlmostEqual(slow, unrepaired(1 - 0.64), delta=0.01)
        self.assertAlmostEqual(mixed, 0.7 * fast + 0.3 * slow, delta=CSV_TOL)

    def test_tide_can_reverse_the_slower_solution(self):
        # Only the slow solution can reach this target west of the link.
        _, events, contacts = self.simulate(current=1, following=0, tide=1.2, target=3.295)["SL0"]
        self.assertGreater(contacts, 0)
        self.assertLess(contacts, events)

    def test_all_reachable_events_make_contact_without_measures(self):
        # The link covers +/-3 sigma. The excluded tails are already absent
        # from exposure before the engine failure rate is applied.
        length = 6371000 * math.radians(0.01)
        expected = 1000 * length * math.erf(3 / math.sqrt(2))
        for sigma in (16, 50, 100, 250, 400):
            with self.subTest(sigma=sigma):
                exposure, events, contacts = self.simulate(sigma=sigma, repair=False)["SL0"]
                self.assertAlmostEqual(exposure / expected, 1, delta=CSV_TOL)
                self.assertGreater(events, 0)
                self.assertAlmostEqual(contacts / events, 1, delta=CSV_TOL)

    def test_each_class_keeps_its_own_lateral_distribution(self):
        # The 60 m class sets the shared bounds at +/-180 m. Of the two
        # sublinks at +/-90 m only the eastern one arrives before 15 minutes.
        # Its contact fraction is 1. Infer the other from the equal mixture.
        for offset in (-20, 0, 20):
            with self.subTest(offset=offset):
                rows = self.simulate(target=3.333, sigma=60, second_offset=offset)
                _, events, contacts = rows["SL0"]
                far = 2 * contacts / events - 1
                self.assertTrue(0 < far < 1)
                # Positive offset is west. Both tails of the narrow class
                # outside the common bounds are negligible (at least 8 sigma).
                east = 0.5 * math.erfc(offset / (20 * math.sqrt(2)))
                _, events, contacts = rows["SL1"]
                self.assertAlmostEqual(contacts / events, east + (1 - east) * far, delta=CSV_TOL)

    def test_rates_scale_with_passages(self):
        single = self.simulate(passages=1000)["SL0"]
        double = self.simulate(passages=2000)["SL0"]
        for one, two in zip(single, double):
            self.assertGreater(one, 0)
            self.assertAlmostEqual(two / (2 * one), 1, delta=CSV_TOL)


if __name__ == "__main__":
    unittest.main()
