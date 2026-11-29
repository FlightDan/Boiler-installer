import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from protocol import (ProtocolError, validate_manifest, validate_package, resolve_plan,
                      safe_extract_archive, DeveloperTrustSession, load_json,
                      verify_signed_index)


def component(identity="core:decky",data=b"ok",target="etc/test",requires=None):
    return {"schema_version":1,"kind":"ComponentManifest","id":identity,"version":"1.0.0",
            "requires":requires or [],"files":[{"source":"payload/test","target":target,
            "sha256":hashlib.sha256(data).hexdigest(),"size":len(data),"mode":420}]}


def package(root):
    (root/"payload").mkdir(); (root/"payload/test").write_bytes(b"ok")
    comp=component()
    manifest={"schema_version":1,"kind":"DevicePackage","id":"device:test","version":"1.0.0",
              "source":{"kind":"local","path":"fixture"},"components":[comp],
              "files":[{"path":"payload/test","sha256":comp["files"][0]["sha256"],"size":2}]}
    (root/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
    return manifest


class ProtocolTests(unittest.TestCase):
    def test_retained_ownership_requires_boolean_and_static_component(self):
        value = component()
        for flag in (0, 1, 'true', [], {}):
            with self.assertRaises(ProtocolError):
                validate_manifest(dict(value, retain_owned_paths=flag))
        validate_manifest(dict(value, retain_owned_paths=True))
        validate_manifest(dict(value, retain_owned_paths=False))
        with self.assertRaises(ProtocolError):
            validate_manifest(dict(value, retain_owned_paths=True, files=[]))
        with self.assertRaises(ProtocolError):
            validate_manifest(dict(value, retain_owned_paths=True, hooks={'apply':'scripts/apply.sh'}))

    def test_device_advice_cannot_contain_executable_or_unbounded_rules(self):
        from protocol.manifest import _hardware_advice
        good = {'mode':'advisory-exact-dmi-v1','pairs':[{'manufacturer':'ONE-NETBOOK','model':'ONEXPLAYER 3'}]}
        _hardware_advice(good)
        for value in ({'mode':'script','pairs':good['pairs']}, dict(good, script='run.sh'),
                      dict(good,pairs=[]), dict(good,pairs=good['pairs']*33),
                      dict(good,pairs=[{'manufacturer':'ONE-NETBOOK','model':'\nONEXPLAYER 3'}]),
                      dict(good,pairs=[{'manufacturer':'ONE-NETBOOK','model':' '*3}]),
                      dict(good,pairs=[{'manufacturer':'ONE-NETBOOK','model':'x'*257}])):
            with self.subTest(value=value), self.assertRaises(ProtocolError): _hardware_advice(value)

    def test_explicit_maintenance_contract_and_legacy_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); manifest=package(root)
            manifest["maintenance_entry"]={"kind":"engine-hooks-v1"}
            validate_manifest(manifest)
            for entry in (True,None,{}, {"kind":"shell"}, {"kind":"engine-hooks-v1","script":"scripts/run.sh"}, "../run.sh"):
                with self.subTest(entry=entry),self.assertRaises(ProtocolError):
                    validate_manifest(dict(manifest,maintenance_entry=entry))
            manifest["maintenance_entry"]="scripts/legacy.sh"
            (root/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
            with self.assertRaisesRegex(ProtocolError,"absent from package inventory"):
                validate_package(root,allow_unsigned=True)

    def test_traversal_and_duplicate_targets(self):
        for target in ("../etc/test","/etc/test","etc/../test","C:/test","etc\\test","etc/CON","etc/test."):
            with self.subTest(target=target),self.assertRaises(ProtocolError):
                validate_manifest(component(target=target))
        c=component(); c["files"].append(dict(c["files"][0],target="ETC/Test"))
        with self.assertRaises(ProtocolError): validate_manifest(c)

    def test_dependency_order_cycle_conflict_collision(self):
        a=component("core:a",target="etc/a",requires=["core:b"])
        b=component("core:b",target="etc/b")
        self.assertEqual([c["id"] for c in resolve_plan([a,b],["core:a"],{})["components"]],["core:b","core:a"])
        b["requires"]=["core:a"]
        with self.assertRaises(ProtocolError): resolve_plan([a,b],["core:a"],{})
        b["requires"]=[]; b["conflicts"]=["core:a"]
        with self.assertRaises(ProtocolError): resolve_plan([a,b],["core:a"],{})
        b.pop("conflicts"); b["files"][0]["target"]="etc/a/child"
        with self.assertRaises(ProtocolError): resolve_plan([a,b],["core:a"],{})

    def test_compatibility_and_modes(self):
        c=component(); c["compatibility"]={"device_ids":["known"]}
        for environment in ({}, {"device_id":"other"}):
            plan = resolve_plan([c], [c["id"]], environment)
            self.assertEqual([item['id'] for item in plan['components']], [c['id']])
            self.assertEqual(plan['device_warnings'][0]['expected_device_ids'], ['known'])
        self.assertEqual(resolve_plan([c], [c['id']], {'device_id':'known'})['device_warnings'], [])
        c['compatibility']['os_ids'] = ['steamos']
        with self.assertRaises(ProtocolError): resolve_plan([c], [c['id']], {'device_id':'other','os_id':'other'})
        self.assertEqual(resolve_plan([c],[c["id"]],{},mode="imported")["components"],[])
        self.assertEqual(len(resolve_plan([component()],["core:decky"],{},mode="vanilla")["components"]),1)

    def test_engine_and_kernel_compatibility(self):
        c=component(); c['minimum_engine_version']='99.0.0'
        with self.assertRaises(ProtocolError): resolve_plan([c],[c['id']],{})
        c['minimum_engine_version']='0.1.0'; c['compatibility']={'kernels':['6.1-known']}
        for env in ({}, {'kernels':['6.1-other']}, {'kernels':['6.1-known','6.1-other']}):
            with self.assertRaises(ProtocolError): resolve_plan([c],[c['id']],env)
        self.assertEqual(len(resolve_plan([c],[c['id']],{'kernels':['6.1-known']})['components']),1)

    def test_exact_inventory_digest_and_session_trust(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); package(root)
            with self.assertRaises(ProtocolError): validate_package(root)
            trust=DeveloperTrustSession(); trust.grant_local(root); trust.validate_local(root)
            with self.assertRaises(ProtocolError): DeveloperTrustSession().validate_local(root)
            (root/"payload/test").write_bytes(b"no")
            with self.assertRaises(ProtocolError): trust.validate_local(root)
            (root/"payload/test").write_bytes(b"ok"); (root/"extra").write_bytes(b"unlisted")
            with self.assertRaises(ProtocolError): trust.validate_local(root)

    def test_duplicate_json_and_mutable_source_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/"x"; p.write_text('{"a":1,"a":2}')
            with self.assertRaises(ProtocolError): load_json(p)
        with self.assertRaises(ProtocolError): DeveloperTrustSession().github_source("owner/repo","main")

    def test_manifest_size_limits_precede_hashing_and_signature_verification(self):
        from protocol.manifest import MAX_MANIFEST
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = root / 'manifest.json'
            with manifest.open('wb') as stream: stream.truncate(MAX_MANIFEST + 1)
            for action in (lambda: load_json(manifest),
                           lambda: validate_package(root, expected_manifest_sha256='0'*64),
                           lambda: verify_signed_index(manifest, root / 'missing.sig')):
                with self.assertRaisesRegex(ProtocolError, 'size limit'): action()
            manifest.write_bytes(b'{}')
            signature = root / 'index.sig'
            with signature.open('wb') as stream: stream.truncate(MAX_MANIFEST)
            with self.assertRaisesRegex(ProtocolError, 'signature exceeds size limit'):
                verify_signed_index(manifest, signature)

    @unittest.skipUnless(os.name == 'posix', 'Nonblocking special-file checks require Linux')
    def test_manifest_fifo_is_rejected_without_waiting_for_a_writer(self):
        with tempfile.TemporaryDirectory() as temporary:
            manifest = Path(temporary) / 'manifest.json'
            os.mkfifo(manifest)
            script = ('import sys\nfrom protocol import load_json, ProtocolError\n'
                      'try: load_json(sys.argv[1])\n'
                      'except ProtocolError as error: print(str(error))\n')
            result = subprocess.run([sys.executable, '-B', '-c', script, str(manifest)],
                                    cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                    # TCG can spend over 10 seconds importing Python's
                                    # protocol dependencies before reaching the FIFO.
                                    # Keep the no-writer regression bounded nevertheless.
                                    text=True, timeout=30, check=True)
            self.assertIn('regular file', result.stdout)

    def test_archive_atomic_and_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); archive=root/"x.zip"; output=root/"out"
            for entries in (("../escape",),("A","a"),("test",)):
                with zipfile.ZipFile(archive,"w") as stream:
                    for name in entries: stream.writestr(name,b"12345")
                with self.assertRaises(ProtocolError): safe_extract_archive(archive,output,max_bytes=4)
                self.assertFalse(output.exists())
            with zipfile.ZipFile(archive,"w") as stream: stream.writestr("payload/test",b"ok")
            safe_extract_archive(archive,output)
            self.assertEqual((output/"payload/test").read_bytes(),b"ok")

    def test_signature_exact_bytes(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
        except ImportError: self.skipTest("cryptography unavailable")
        key=Ed25519PrivateKey.generate()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); index=root/"index.json"; signature=root/"index.sig"; pem=root/"key.pem"
            index.write_bytes(json.dumps({"schema_version":1,"kind":"DeviceIndex","id":"index:devices","version":"1.0.0","generated_at":"2026-10-22T00:00:00Z","sequence":1,"packages":[]}).encode())
            pem.write_bytes(key.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
            signature.write_bytes(key.sign(index.read_bytes()))
            verify_signed_index(index,signature,pem)
            index.write_bytes(index.read_bytes()+b"\n")
            with self.assertRaises(ProtocolError): verify_signed_index(index,signature,pem)

    def test_hdr_common_lua_requires_independent_lock_digest_while_profiles_extend(self):
        import copy
        from protocol import hdr_contract

        extended_profiles = dict(
            hdr_contract.PROFILES,
            **{"ayaneo-3": dict(full_frame=450, peak=1000, vendor="BOE", model="AY3-PANEL", timing=None)},
        )
        payload_files = [
            {"path": "payload/game/common.lua", "size": hdr_contract.COMMON_SIZE, "sha256": hdr_contract.COMMON_SHA256},
        ]
        for key in extended_profiles:
            raw = hdr_contract.profile_bytes(key, extended_profiles)
            payload_files.append({
                "path": f"payload/game/{key}.lua",
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            })
        resource = {
            "id": hdr_contract.IDENTITY,
            "version": hdr_contract.VERSION,
            "profiles": extended_profiles,
            "payload": {"files": payload_files},
            "dependencies": [],
            "hardware_requires": copy.deepcopy(hdr_contract.FACTS),
            "verify": {"kind": "sha256-v1"},
            "restore": {"kind": "transaction-backup-v1"},
            "install": {
                "kind": hdr_contract.KIND,
                "files": [
                    {
                        "source": "payload/game/common.lua",
                        "target": hdr_contract.TARGET + "98-boiler-gamma22.lua",
                        "scope": "shared-home",
                        "mode": 420,
                    }
                ],
            },
        }
        hdr_contract.validate_contract(resource)

        forged_sha = copy.deepcopy(resource)
        forged_sha["payload"]["files"][0]["sha256"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "HDR common implementation differs from the reviewed fixed handler"):
            hdr_contract.validate_contract(forged_sha)

        forged_size = copy.deepcopy(resource)
        forged_size["payload"]["files"][0]["size"] = hdr_contract.COMMON_SIZE + 1
        with self.assertRaisesRegex(ValueError, "HDR common implementation differs from the reviewed fixed handler"):
            hdr_contract.validate_contract(forged_size)

    def test_compatibility_supports_os_builds_and_subset_kernels(self):
        from protocol.manifest import compatible

        comp = dict(
            component(),
            compatibility={
                "architectures": ["x86_64"],
                "os_ids": ["steamos"],
                "os_versions": ["3.10"],
                "os_builds": ["20260924.1000"],
                "kernels": ["7.2.4-valve1", "7.2.4-valve2"],
            },
        )
        validate_manifest(comp)
        base_env = {
            "architecture": "x86_64",
            "os_id": "steamos",
            "os_version": "3.10",
            "os_build": "20260924.1000",
            "kernels": ["7.2.4-valve1"],
        }
        self.assertTrue(compatible(comp, base_env))
        self.assertFalse(compatible(comp, dict(base_env, os_build="20261201.9999")))
        self.assertFalse(compatible(comp, dict(base_env, kernels=[])))
        self.assertFalse(compatible(comp, dict(base_env, kernels=["7.2.4-valve1", "7.2.4-unreviewed"])))


if __name__=="__main__": unittest.main()
