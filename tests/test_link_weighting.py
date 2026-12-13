# Licensed under the European Union Public Licence (EUPL), Version 1.2.
"""Link contacts with synthetic targets ahead of the ship and across the drift."""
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
CSV_TOL = 1.1e-5  # Ratios of values printed with six significant digits.
ROUTE_METRES = 80
EARTH_RADIUS = 6371000


class LinkWeightingTest(unittest.TestCase):
    def simulate(self, *, distance=600, avoidance=False, half_width=0.5,
                 classes=((170, 16, 1000),), factor=3e-8, drift=False):
        """Each traffic class specifies vessel length, lateral sigma and passages/year."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("Area", "Traffic", "ModelData", "Causation", "Measures"):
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

            # A straight northbound link, a transverse target for powered
            # contacts and a second line intercepting the eastward drift.
            vertices = read("Area/vertices.csv")
            lat, lon = map(float, vertices[0][1:3])
            end = lat + math.degrees(ROUTE_METRES / EARTH_RADIUS)
            target = end + math.degrees(distance / EARTH_RADIUS)
            dx = math.degrees(half_width / (EARTH_RADIUS * math.cos(math.radians(lat))))
            vertices[1][1] = end
            vertices[3][1:] = [target, lon - dx]
            vertices[4][1:] = [target, lon + dx]
            vertices.extend([[5, lat - 0.02, lon + 0.08], [6, lat + 0.02, lon + 0.08]])
            replace("Area/vertices.csv", vertices)
            replace("Area/objects.csv", [["ahead", "line", 2, 3, 4, 0, "ahead"],
                                         ["east", "line", 2, 5, 6, 0, "east"]])

            template = read("Traffic/shipcategories.csv")[0]
            categories, links, traffic, factors = [], [], [], []
            for i, (length, sigma, rate) in enumerate(classes):
                uid, data = f"SC{i}", f"D{i}"
                categories.append([uid, template[1], length, *template[3:]])
                links.append([f"T{i}", uid, "L0", data])
                traffic.append([data, rate, "", 0, sigma])
                factors.append([uid, 0, 1e-8, factor])
            replace("Traffic/shipcategories.csv", categories)
            replace("Traffic/shiplinks.csv", links)
            replace("ModelData/shiplinkdata.csv", traffic)
            replace("Causation/causationfactors.csv", factors)
            (root / "Measures/config.yaml").write_text(
                'apiVersion: "0.0.1"\ndriftMeasures:\n  engineRepair: false\n'
                '  anchoring: false\n  passingDistance: false\nramMeasures:\n'
                f'  avoidance: {str(avoidance).lower()}\n')

            subprocess.run([str(CLI.resolve()), "--config-yaml", "config.yaml", "--actions", "actions.txt"],
                           cwd=root, check=True, timeout=30)
            with (root / "Results/linkobject.csv").open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 2 * len(classes))
            self.assertEqual({(r["trafficUID"], r["objectUID"]) for r in rows},
                             {(f"T{i}", obj) for i in range(len(classes)) for obj in ("ahead", "east")})
            obj, mode = ("east", "drift") if drift else ("ahead", "ram")
            return {r["trafficUID"]: tuple(float(r[mode + key]) for key in ("Exposure", "Events", "Collisions"))
                    for r in rows if r["objectUID"] == obj}

    def test_reachable_drift_events_are_counted_once(self):
        # With no drift measures the whole eastward drift reaches the line.
        # The tails beyond three standard deviations were already excluded.
        expected = 1000 * ROUTE_METRES * math.erf(3 / math.sqrt(2))
        for sigma in (16, 66, 250):
            with self.subTest(sigma=sigma):
                exposure, events, contacts = self.simulate(drift=True, classes=[(170, sigma, 1000)])["T0"]
                self.assertAlmostEqual(exposure / expected, 1, delta=CSV_TOL)
                self.assertGreater(events, 0)
                self.assertAlmostEqual(contacts / events, 1, delta=CSV_TOL)

    def test_no_avoidance_preserves_all_events(self):
        for sigma in (16, 33, 66, 100, 250):
            with self.subTest(sigma=sigma):
                exposure, events, contacts = self.simulate(
                    half_width=2000, classes=[(170, sigma, 1000)])["T0"]
                self.assertGreater(events, 0)
                self.assertAlmostEqual(events / (3e-8 * exposure), 1, delta=CSV_TOL)
                self.assertAlmostEqual(contacts / events, 1, delta=CSV_TOL)

    def test_classes_share_bounds_but_keep_their_own_weights(self):
        # The 66 m class sets the shared bounds at +/-198 m. The two
        # sublinks are symmetric, so the traffic mass is the only difference.
        rows = self.simulate(half_width=2000, classes=[(170, 33, 1000), (170, 66, 1000)])
        expected = math.erf(3 / math.sqrt(2)) / math.erf(6 / math.sqrt(2))
        for narrow, wide in zip(rows["T0"], rows["T1"]):
            self.assertGreater(narrow, 0)
            self.assertAlmostEqual(wide / narrow, expected, delta=CSV_TOL)

    def test_avoidance_matches_mean_over_approach(self):
        # A 1 m target subtends at most +/-0.0034 rad. Each half-bin's
        # central ray reaches it from the entire link. Average the model's
        # exp(-0.1 * distance / length) independently along the approach.
        for distance in (150, 600, 3000):
            for length in (80, 170, 300):
                with self.subTest(distance=distance, length=length):
                    _, events, contacts = self.simulate(
                        distance=distance, avoidance=True, classes=[(length, 16, 1000)])["T0"]
                    self.assertGreater(events, 0)
                    samples = 256
                    expected = math.fsum(
                        math.exp(-0.1 * (distance + ROUTE_METRES * (i + 0.5) / samples) / length)
                        for i in range(samples)) / samples
                    self.assertAlmostEqual(contacts / events / expected, 1, delta=2e-5)

    def test_rate_scales_once_and_zero_factor_disables_contacts(self):
        base = self.simulate(avoidance=True)["T0"]
        double = self.simulate(avoidance=True, classes=[(170, 16, 2000)])["T0"]
        for one, two in zip(base, double):
            self.assertGreater(one, 0)
            self.assertAlmostEqual(two / (2 * one), 1, delta=CSV_TOL)
        exposure, events, contacts = self.simulate(factor=0)["T0"]
        self.assertEqual(exposure, base[0])
        self.assertEqual((events, contacts), (0, 0))


if __name__ == "__main__":
    unittest.main()
