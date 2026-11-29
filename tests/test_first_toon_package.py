"""A new model can build a first unsigned package directly from TOON."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
import test_toon_runtime_catalog as fixtures
from test_toon_runtime_catalog import catalog, ROOT

from scripts.trusted_git import resolve_git_executable
GIT=resolve_git_executable()

class FirstPackageTests(unittest.TestCase):
    def test_new_model_builds_and_checks_selected_sources_and_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=fixtures.ToonRuntimeCatalogTests().source_fixture(root)
            parser=catalog.decoder(source); path=source/'devices/example/future.toon'
            model=parser.loads(path.read_bytes())
            attribution='brands/example/future/provenance.json'
            original_source=dict(repository='ExampleAuthor/original-driver',commit='b'*40,
                                 files=['driver.py'],license='MIT')
            (source/attribution).write_text(json.dumps(original_source),encoding='utf-8')
            model['components'][0].update(recommendation='optional',sources=[attribution])
            path.write_text(parser.dumps(model),encoding='utf-8')
            guide=json.loads(catalog.views(source)['brands/example/future/manifest.json'])
            self.assertIn(attribution,guide['components'][0]['sources'])
            self.assertEqual(json.loads((source/attribution).read_bytes()),original_source)
            shared='common/audio/realtek/alc245/speaker-route/source.toon'
            audio='common/audio/realtek/alc245/speaker-route/final/speaker_route.py'
            reference=dict(schema_version=1,kind='BoilerModelCommonReferences',model_id='device:example-future',
                source_only=True,resources=[dict(id='resource:oxp3-speaker-route',source=shared)],boot_policies=[dict(id='ssd:gm7-boot-repair',version=1,source='common/ssd/acer/gm7/components.toon',component_ref='ssd-gm7-boot-repair')])
            model['resource_model']['resources']=[dict(id='resource:fixture')]
            model['resource_model']['common_references']=reference
            ref=source/'brands/example/future/common-device-sources.toon'
            ref.write_text(parser.dumps(reference),encoding='utf-8')
            model['source_inventory']='model-source-files.json'
            model['source_revision']=dict(kind='github',repository='ExampleContributor/handheld-fix',commit='a'*40)
            definition='brands/example/future/shared-components.toon'
            license='brands/example/future/LICENSE'
            payload=b'fixture\n'
            component=dict(schema_version=1,kind='ComponentManifest',version='0.1.0',default=True,resource_id='resource:fixture',
                license_files=[license],files=[dict(source='payload/config',target='etc/future.conf',mode=420,
                    size=len(payload),sha256=hashlib.sha256(payload).hexdigest())],hooks=dict(verify='scripts/verify.sh'))
            (source/definition).write_text(parser.dumps(dict(schema_version=1,kind='BoilerComponentDefinitions',
                definitions=dict(fixture=component))),encoding='utf-8')
            (source/license).write_text('Synthetic test license',encoding='utf-8')
            gm7=parser.loads((source/'common/ssd/acer/gm7/components.toon').read_bytes())['definitions']['ssd-gm7-boot-repair']
            model['build']=dict(adapter='toon-package-v1',complete=True,missing=[],materials=[],inputs=[],sources=[
                dict(source='payload/config',path='brands/example/future/config'),
                dict(source='scripts/verify.sh',path='brands/example/future/verify.sh'),
                dict(source=attribution,path=attribution),dict(source=license,path=license)],
                resource_bindings=[dict(id='resource:fixture',definition=definition,key='fixture',component='future:fixture')])
            authored=dict(component,id='future:fixture')
            authored['files']=[{k:v for k,v in row.items() if k not in ('size','sha256')} for row in component['files']]
            model['package']=dict(schema_version=1,kind='DevicePackage',id='device:example-future',version='0.1.0-test.1',
                minimum_engine_version='0.1.3',components=[authored,dict(gm7,id='shared:gm7')])
            path.write_text(parser.dumps(model),encoding='utf-8')
            index_path=source/'model-source-files.json'; index=json.loads(index_path.read_bytes())
            for name,data in [('brands/example/future/config',b'fixture\n'),('brands/example/future/verify.sh',b'#!/bin/sh\nexit 0\n'),
                              (attribution,(source/attribution).read_bytes()),(definition,(source/definition).read_bytes()),
                              (license,(source/license).read_bytes())]:
                dest=source/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)
                index['files'].append(dict(path=name,size=len(data),sha256=hashlib.sha256(data).hexdigest()))
            index_path.write_text(json.dumps(index),encoding='utf-8')
            def cli(action,output=None,extra=()):
                cmd=[sys.executable,'-B',str(ROOT/'scripts/toon_catalog.py'),action,'--catalog-root',str(source),'--model','device:example-future']
                if output is not None: cmd+=['--output',str(output)]
                return subprocess.run(cmd+list(extra),capture_output=True,text=True,encoding='utf-8')
            pre=cli('preflight');self.assertEqual(pre.returncode,0,pre.stderr+pre.stdout)
            output=root/'local'; result=cli('canonical-build',output);self.assertEqual(result.returncode,0,result.stderr)
            manifest=json.loads((output/'package/manifest.json').read_bytes())
            self.assertEqual(manifest['source']['kind'],'local')
            self.assertEqual(manifest['trust']['status'],'unsigned-development')
            self.assertEqual(manifest['components'][0]['files'][0]['size'],8)
            with zipfile.ZipFile(output/'package.zip') as archive:
                self.assertEqual(archive.read('scripts/verify.sh'),b'#!/bin/sh\nexit 0\n')
                self.assertNotIn(audio,archive.namelist())
                self.assertIn('common/audio/realtek/alc245/speaker-route/licenses/MIT.txt',archive.namelist())
                self.assertIn('common/audio/realtek/alc245/speaker-route/licenses/AGPL-3.0.txt',archive.namelist())
                self.assertEqual(manifest['components'][1]['ssd_boot_policy']['id'],'ssd:gm7-boot-repair')
            original=path.read_bytes()
            selected_model=json.loads(json.dumps(model))
            selected_model['build']['sources'].append(dict(source=audio,path=audio))
            path.write_text(parser.dumps(selected_model),encoding='utf-8')
            selected_output=root/'selected'; selected=cli('build',selected_output)
            self.assertEqual(selected.returncode,0,selected.stdout+selected.stderr)
            with zipfile.ZipFile(selected_output/'package.zip') as archive:
                self.assertEqual(archive.read(audio),(source/audio).read_bytes())
            private_model=json.loads(json.dumps(model))
            private_model['resource_model']['resources']=[]
            del private_model['build']['resource_bindings']
            path.write_text(parser.dumps(private_model),encoding='utf-8')
            private=cli('preflight');self.assertEqual(private.returncode,0,private.stdout+private.stderr)
            model['package']['components'][0]['files'][0]['target']='etc/wrong.conf'
            path.write_text(parser.dumps(model),encoding='utf-8')
            bad=cli('preflight');self.assertNotEqual(bad.returncode,0)
            self.assertIn('differs from complete locked definition',bad.stdout+bad.stderr)
            model['package']['components'][0]['files'][0]['target']='etc/future.conf'
            model['resource_model']['resources'].append(dict(id='resource:unimplemented'))
            path.write_text(parser.dumps(model),encoding='utf-8')
            bad=cli('preflight');self.assertNotEqual(bad.returncode,0)
            self.assertIn('Requested model resources are not all provided',bad.stdout+bad.stderr)
            path.write_bytes(original)
            def git(*args): return subprocess.check_output([GIT,'-C',str(source),*args],stderr=subprocess.STDOUT)
            git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
            git('remote','add','origin','https://github.com/FlightDan/Boiler-adaptations.git')
            git('add','devices/example/future.toon','model-source-files.json','brands/example/future/config','brands/example/future/verify.sh',attribution,definition,license,'common/audio/realtek/alc245/speaker-route','common/ssd/acer/gm7/components.toon')
            if (source/'device.json').is_file():
                git('add', 'device.json')
            git('commit','-qm','Synthetic source');commit=git('rev-parse','HEAD').decode().strip()
            signed_candidate=root/'git-bound'; result=cli('build',signed_candidate,['--source-commit',commit])
            self.assertEqual(result.returncode,0,result.stderr)
            manifest=json.loads((signed_candidate/'package/manifest.json').read_bytes())
            self.assertEqual(manifest['source'],dict(kind='github',repository='FlightDan/Boiler-adaptations',commit=commit))
            self.assertEqual(manifest['trust'],dict(status='index-signature-required',official_release=False))
            if (source/'index.json').is_file():
                slug = 'plugin:fixture'
                descriptor = dict(schema_version=1, kind='BoilerComponentDescriptor', id=slug,
                    name={'en':'Fixture plugin','zh':'插件夹具'}, description={'en':'Synthetic test','zh':'仅用于测试'},
                    category='plugins', applicability={}, references=[], installation=dict(kind='engine-hooks-v1',
                        script='install.sh', phases=['apply','verify','restore'], source='Test fixture',
                        version='1.0.0', provenance='No installed software'), tests=[])
                index_file = source/'index.json'
                index_value = json.loads(index_file.read_bytes())
                script = (b'#!/bin/bash\n# boiler-script: 1\nset -eu\ntarget="$2/etc/catalog-fixture"\n'
                          b'case "$1" in\napply) printf "fixture\\n" > "$target" ;;\n'
                          b'verify) test "$(cat "$target")" = fixture ;;\n'
                          b'restore) rm -- "$target" ;;\n*) exit 2 ;;\nesac\n')
                hook_model=parser.loads(original)
                base_slug = 'plugin:fixture-base'
                hook_model['catalog_components']=[slug, base_slug]
                guide = hook_model['components'][0]
                guide['id'] = 'fixture'
                hook_model['components'].extend([
                    dict(guide, id='test-extension', catalog_id=slug, dependencies=['test-prerequisite', guide['id']]),
                    dict(guide, id='test-prerequisite', catalog_id=base_slug, dependencies=[]),
                ])
                path.write_text(parser.dumps(hook_model),encoding='utf-8')
                catalog_files = {}
                base_script = script.replace(b'/etc/catalog-fixture', b'/etc/catalog-prerequisite')
                for directory, identity, contents in (('fixture', slug, script), ('fixture-base', base_slug, base_script)):
                    folder = 'common/decky/' + directory
                    descriptor_path = folder + '/component.json'
                    component_detail = dict(descriptor, id=identity)
                    summary = {key: component_detail[key] for key in ('id', 'name', 'description', 'category', 'tests')}
                    index_value['components'].append(dict(summary, path=descriptor_path, installation={'kind':'engine-hooks-v1'}))
                    catalog_files[descriptor_path] = json.dumps(component_detail).encode()
                    catalog_files[folder + '/install.sh'] = contents
                catalog_files['index.json'] = json.dumps(index_value).encode()
                for name, raw in catalog_files.items():
                    target=source/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
                    index['files']=[row for row in index['files'] if row['path']!=name]
                    index['files'].append(dict(path=name,size=len(raw),sha256=hashlib.sha256(raw).hexdigest()))
                index_path.write_text(json.dumps(index),encoding='utf-8')
                git('add', 'devices/example/future.toon', 'model-source-files.json', *catalog_files)
                git('commit','-qm','Synthetic catalog plugin contribution'); commit=git('rev-parse','HEAD').decode().strip()
                output=root/'catalog-hook'; result=cli('build',output,['--source-commit',commit])
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                package=json.loads((output/'package/manifest.json').read_bytes())
                component=next(row for row in package['components'] if row['id']==slug)
                self.assertEqual(set(component['hooks']),{'apply','verify','restore'})
                self.assertEqual(component['requires'], [base_slug, 'future:fixture'])
                with zipfile.ZipFile(output/'package.zip') as archive:
                    self.assertEqual(json.loads(archive.read('manifest.json')), package)
                    self.assertEqual(archive.read('scripts/catalog/plugin/fixture/device.sh'),script)
                    self.assertEqual(archive.read('scripts/catalog/plugin/fixture-base/device.sh'), base_script)
                    for phase, name in component['hooks'].items():
                        self.assertIn(('device.sh" '+phase+' "$1"').encode(), archive.read(name))
                sys.path.insert(0, str(ROOT/'components'))
                try:
                    from integration import device_plan
                finally:
                    sys.path.remove(str(ROOT/'components'))
                payload_root = root/'install-payload'
                shutil.copytree(output/'package', payload_root/'device-packages/example-future')
                digest = hashlib.sha256((output/'package/manifest.json').read_bytes()).hexdigest()
                options = dict(device_package='example-future', device_manifest_sha256=digest,
                               device_trust='developer-session', device_components=[slug])
                _, planned, _, _ = device_plan(payload_root, options, dict(ID='steamos', VERSION_ID='3.8.14', KERNELS=[]))
                self.assertEqual([row['id'] for row in planned], [base_slug, 'future:fixture', slug])
                if os.name == 'posix' and os.geteuid() == 0:
                    from maintenance.engine import Engine, MaintenanceError
                    from maintenance.models import execute_script_restore, plan_script_restore, record_owned_components
                    target = root/'synthetic-guest'; (target/'etc').mkdir(parents=True)
                    engine = Engine(target)
                    with self.assertRaisesRegex(MaintenanceError, 'explicit privileged authorization'):
                        engine.apply(planned[0], output/'package')
                    for row in planned:
                        installed = engine.apply(row, output/'package', allow_hooks=True)
                        self.assertEqual(installed['status'], 'committed')
                    self.assertEqual((target/'etc/catalog-prerequisite').read_text(), 'fixture\n')
                    self.assertEqual((target/'etc/catalog-fixture').read_text(), 'fixture\n')
                    record_owned_components(engine, package['id'], digest, [base_slug, slug])
                    for identity in (slug, base_slug):
                        plan = plan_script_restore(target, package['id'], identity, output/'package')
                        execute_script_restore(target, plan, output/'package', reviewed_sha256=plan['review_sha256'])
                    self.assertFalse((target/'etc/catalog-fixture').exists())
                    self.assertFalse((target/'etc/catalog-prerequisite').exists())
                valid_toon = path.read_bytes()
                duplicate = parser.loads(valid_toon)
                duplicate['components'].append(dict(duplicate['components'][-1], id='duplicate-prerequisite'))
                path.write_text(parser.dumps(duplicate), encoding='utf-8')
                bad = cli('preflight')
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn('Duplicate model catalog component mapping', bad.stdout + bad.stderr)
                path.write_bytes(valid_toon)
            path.write_text(path.read_text(encoding='utf-8')+'\n',encoding='utf-8')
            bad=cli('build',root/'changed',['--source-commit',commit]);self.assertNotEqual(bad.returncode,0)
            self.assertIn('differs from exact Git commit',bad.stderr)
            (source/'brands/example/future/config').write_bytes(b'tampered')
            bad=cli('preflight');self.assertNotEqual(bad.returncode,0)
            self.assertIn('differs from canonical inventory',bad.stdout+bad.stderr)

if __name__=='__main__':unittest.main()


