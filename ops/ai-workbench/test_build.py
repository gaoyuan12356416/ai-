"""Verify a self-contained build and reversible two-root release, entirely in a temporary directory."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

import build
import deploy_ui as deploy


class ReleaseTests(unittest.TestCase):
    def test_all_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            manifest = build.build(output)
            self.assertEqual(set(manifest), set(deploy.ASSETS) | set(json.loads((build.HERE/'dependencies.json').read_text())))
            for name, (_, expected) in manifest.items():
                self.assertEqual(deploy.digest(output/name), expected)

    def test_round_trip_and_concurrent_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            roots = (base/'origin', base/'web')
            assets = {}
            for root in roots:
                root.mkdir()
                for name, (_, expected) in deploy.ASSETS.items():
                    p = root/name
                    p.write_text("before-"+name)
                    assets[name] = [deploy.digest(p), expected]
            with patch.multiple(deploy, BASE=base, ROOTS=roots, ASSETS=assets):
                deploy.main("check","test")
                deploy.main("apply","test")
                for root in roots:
                    for name, (_, expected) in assets.items():
                        self.assertEqual(deploy.digest(root/name),expected)
                # A concurrent edit in either root must stop rollback before any replacement.
                target = roots[-1]/deploy.NAMES[0]
                original = target.read_bytes()
                target.write_bytes(b'other-release')
                with self.assertRaises(RuntimeError):
                    deploy.main("rollback","test")
                target.write_bytes(original)
                deploy.main("rollback","test")
                for root in roots:
                    for name, (before, _) in assets.items():
                        self.assertEqual(deploy.digest(root/name),before)
