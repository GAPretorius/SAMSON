# Licensed under the European Union Public Licence (EUPL), Version 1.2.
"""Exercise both native drift solutions with the public engine-repair case."""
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


class StrongCurrentTest(unittest.TestCase):
    def collision_share(self, following, target_lon, tide=0.0):
        # The ship in this case has about 0.64 m/s of wind and wave drift.
        # A 1 m/s eastward current carries both wind solutions east before tide.
        with tempfile.TemporaryDirectory() as tmp:
            study = Path(tmp)
            for name in ("Area", "Traffic", "ModelData", "Causation", "Measures"):
                shutil.copytree(CASE / name, study / name)
            for name in ("config.yaml", "actions.txt"):
                shutil.copyfile(CASE / name, study / name)

            area = study / "Area"

            def table(name, rows):
                path = area / (name + ".csv")
                header = path.read_text().splitlines()[0]
                with path.open("w", newline="") as stream:
                    stream.write(header + "\n")
                    csv.writer(stream).writerows(rows)

            # Move only the two endpoints of the target line in the fixture.
            with (area / "vertices.csv").open(newline="") as stream:
                vertices = list(csv.reader(stream))[1:]
            for vertex in vertices:
                if vertex[0] in ("3", "4"):
                    vertex[2] = target_lon
            table("vertices", vertices)
            table("current", [(0, "CT0", 1, 0, 1)])
            table("tide", [(0, "TT0", tide, math.tau / (12 * 3600), 0)])
            # Equal-width wind sectors about east and west. East straddles zero.
            width = 0.001
            sectors = [(0, following), (width, 0), (math.pi - width, 1 - following),
                       (math.pi + width, 0), (math.tau - width, following)]
            table("winddirection", [(i, "WST00WDT00", a, p) for i, (a, p) in enumerate(sectors)])

            subprocess.run([str(CLI.resolve()), "--config-yaml", "config.yaml", "--actions", "actions.txt"],
                           cwd=study, check=True, timeout=30)
            with (study / "Results/linkobject.csv").open(newline="") as stream:
                row, = csv.DictReader(stream)
            events = float(row["driftEvents"])
            self.assertGreater(events, 0)
            return float(row["driftCollisions"]) / events

    def test_repair_uses_each_arrival_time(self):
        # About 5.4 km to the east. Transit times are about 0.91 and 4.15 hours.
        fast = self.collision_share(1, 3.405)
        slow = self.collision_share(0, 3.405)
        mixed = self.collision_share(0.7, 3.405)

        # Native repair survival beyond 15 minutes, allowing for spatial bins.
        def unrepaired(speed):
            hours = 5400 / speed / 3600
            return 1 / (1 + 1.5 * (hours - 0.25))

        self.assertAlmostEqual(fast, unrepaired(1 + 0.64), delta=0.01)
        self.assertAlmostEqual(slow, unrepaired(1 - 0.64), delta=0.01)
        self.assertAlmostEqual(mixed, 0.7 * fast + 0.3 * slow, delta=1e-5)

    def test_tide_can_reverse_the_slower_solution(self):
        # Only the slow solution can move back to the object west of the link.
        share = self.collision_share(0, 3.295, tide=1.2)
        self.assertGreater(share, 0)
        self.assertLess(share, 1)


if __name__ == "__main__":
    unittest.main()
