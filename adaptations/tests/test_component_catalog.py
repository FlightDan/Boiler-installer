import importlib.util
import json
import shutil
import unittest
from pathlib import Path
import test_model_identity as model_tests
ROOT = model_tests.ROOT

spec = importlib.util.spec_from_file_location('catalog', ROOT/'scripts/generate-component-catalog.py')
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)

class CatalogTests(unittest.TestCase):
    def test_gm7_is_listed_in_hardware(self):
        descriptor = json.loads((ROOT/'common/catalog-options/ssd-gm7-boot-repair/component.json').read_text(encoding='utf-8'))
        index = json.loads((ROOT/'index.json').read_text(encoding='utf-8'))
        row = next(item for item in index['components'] if item['id'] == 'ssd:gm7-boot-repair')
        self.assertEqual(descriptor['category'], 'hardware')
        self.assertEqual(row['category'], 'hardware')
        self.assertEqual(row['installation']['group'], 'repairs')

    def setUp(self):
        model_tests.IdentityTests.setUp(self)
        for source in (ROOT/'common').rglob('component.json'):
            dest = self.root/source.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)

    def test_contributor_plugin_evidence_and_new_model(self):
        plugin = self.root/'common/decky/example'
        plugin.mkdir(parents=True)
        (plugin/'install.sh').write_text('# fixture only\n', encoding='utf-8')
        desc = {'schema_version':1,'kind':'BoilerComponentDescriptor','id':'plugin:example',
                'name':{'en':'Example','zh':'示例'},'category':'plugins',
                'description':{'en':'Example','zh':'示例'},'applicability':{},'references':[],
                'installation':{'kind':'engine-hooks-v1','script':'install.sh','phases':['apply','verify','restore'],
                                'source':'https://example.invalid/plugin','version':'1.2.3','provenance':'fixture'},
                'tests':[{'version':'1.2.3','hardware':'fixture','test':'mock','result':'pass','evidence':'private detail'}]}
        (plugin/'component.json').write_text(json.dumps(desc),encoding='utf-8')
        existing = self.root/'common/network/intel/be201/component.json'
        existing_desc = json.loads(existing.read_text(encoding='utf-8'))
        existing_desc['tests'].append({'version':'fixture-version','hardware':'fixture-hardware',
                                       'test':'fixture-test','result':'fixture-result','evidence':'fixture-detail'})
        existing.write_text(json.dumps(existing_desc),encoding='utf-8')
        src = self.root/'brands/onexplayer/oxp3'; dest = self.root/'brands/example/oxp3'
        shutil.copytree(src,dest)
        path = self.root/'devices/example/oxp3.toon'; path.parent.mkdir(parents=True)
        model = catalog.identity.common.toon_format.loads((self.root/'devices/onexplayer/oxp3.toon').read_text(encoding='utf-8'),strict=True)
        model['canonical_id']='device:example-oxp3'; model['legacy_aliases']={'guide':[],'package':[]}
        model['id']='guide:example-oxp3'; model['runtime']['id']='device:example-oxp3'
        model['resource_model']['id']='device:example-oxp3'
        refs=model['resource_model']['common_references']; refs['model_id']='device:example-oxp3'
        refs['resources']=[next(r for r in refs['resources'] if r['id']=='resource:bmi260-gyro')]; refs.pop('boot_policies')
        next(c for c in model['components'] if c['id']=='gyro')['sources']=['brands/example/oxp3/common-device-sources.toon']
        (dest/'common-device-sources.toon').unlink()
        model['device_record_path']='devices/example-oxp3.json'; model['guide']='brands/example/oxp3/model.md'
        model['catalog_components'].append('plugin:example')
        model_tests.IdentityTests.save(self,path,model)
        catalog.generate(self.root)
        index=json.loads((self.root/'index.json').read_text(encoding='utf-8'))
        row=next(r for r in index['components'] if r['id']=='plugin:example')
        self.assertEqual(row['installation'],{'kind':'engine-hooks-v1'})
        existing_row = next(r for r in index['components'] if r['id']=='resource:intel-be201-firmware')
        self.assertEqual(existing_row['tests'], [{'version':'fixture-version','hardware':'fixture-hardware',
                                                'test':'fixture-test','result':'fixture-result'}])
        self.assertEqual(row['tests'],[{k:desc['tests'][0][k] for k in ('version','hardware','test','result')}])
        models=catalog.identity.common.toon_format.loads((self.root/'models.toon').read_text(encoding='utf-8'),strict=True)
        self.assertIn('device:example-oxp3',[m['id'] for m in models['models']])
        catalog.generate(self.root,check=True)
        desc['installation']['version'] = 'latest'
        (plugin/'component.json').write_text(json.dumps(desc),encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Invalid engine hooks'): catalog.generate(self.root)
        desc['installation']['version'] = '1.2.3'
        (plugin/'component.json').write_text(json.dumps(desc),encoding='utf-8')
        (self.root/'index.json').write_text('{}',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'Generated view differs'): catalog.generate(self.root,check=True)

    def test_rejects_duplicate_id_missing_hook_and_bad_mapping(self):
        original = self.root/'common/catalog-options/core-decky/component.json'
        duplicate = self.root/'common/decky/duplicate/component.json'
        duplicate.parent.mkdir(parents=True)
        shutil.copy2(original, duplicate)
        with self.assertRaisesRegex(ValueError, r'Duplicate component ID .*core-decky/component.json.*duplicate/component.json'):
            catalog.generate(self.root)
        duplicate.unlink()
        descriptor = json.loads(original.read_text(encoding='utf-8'))
        descriptor['installation'] = {'kind':'engine-hooks-v1', 'script':'install.sh', 'phases':['apply','verify','restore'],
                                      'source':'https://example.invalid', 'version':'1', 'provenance':'fixture'}
        original.write_text(json.dumps(descriptor), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Invalid engine hooks'): catalog.generate(self.root)
        shutil.copy2(ROOT/'common/catalog-options/core-decky/component.json', original)
        path = self.root/'devices/onexplayer/oxp3.toon'
        model = catalog.identity.common.toon_format.loads(path.read_text(encoding='utf-8'), strict=True)
        model['components'][0]['catalog_id'] = 'plugin:missing'
        model_tests.IdentityTests.save(self,path,model)
        with self.assertRaisesRegex(ValueError, 'component mapping'): catalog.generate(self.root)

    def test_wireless_descriptions_are_deterministic_and_checked(self):
        catalog.generate(self.root)
        index_path = self.root/'index.json'
        generated = index_path.read_bytes()
        rows = json.loads(generated)['components']
        self.assertEqual([row['id'] for row in rows], sorted(row['id'] for row in rows))
        firmware_ids = {f'{connection}:{vendor}' for connection in ('wifi', 'bluetooth')
                        for vendor in ('intel', 'realtek', 'mediatek')}
        firmware_ids.add('resource:intel-be201-firmware')
        wireless = {row['id']: row for row in rows if row['category'] == 'wireless'}
        self.assertLessEqual(firmware_ids, set(wireless))
        for component_id in sorted(firmware_ids):
            row = wireless[component_id]
            descriptor = json.loads((self.root/row['path']).read_bytes())
            self.assertEqual(row['description'], descriptor['description'])
            self.assertIn('通用固件', row['description']['zh'])
        catalog.generate(self.root)
        self.assertEqual(generated, index_path.read_bytes())

        path = self.root/'common/catalog-options/wifi-intel/component.json'
        descriptor = json.loads(path.read_bytes())
        descriptor['description']['zh'] = '修改后的摘要'
        path.write_bytes(catalog.identity.json_bytes(descriptor))
        with self.assertRaisesRegex(ValueError, 'Generated view differs: index.json'):
            catalog.generate(self.root, check=True)
        self.assertEqual(generated, index_path.read_bytes())
        del descriptor['description']
        path.write_bytes(catalog.identity.json_bytes(descriptor))
        with self.assertRaisesRegex(ValueError, r'wifi-intel/component.json: description'):
            catalog.generate(self.root)

    def test_invalid_descriptor_directory_names_are_reported(self):
        path = self.root/'common/invalid folder/component.json'
        path.parent.mkdir()
        shutil.copy2(self.root/'common/catalog-options/wifi-intel/component.json', path)
        with self.assertRaisesRegex(ValueError, 'Invalid or duplicate component descriptor path: common/invalid folder/component.json'):
            catalog.generate(self.root)

    def test_invalid_descriptor_and_model_reference(self):
        path=self.root/'common/catalog-options/core-decky/component.json'
        desc=json.loads(path.read_text(encoding='utf-8')); desc['references']=['../escape']
        path.write_text(json.dumps(desc),encoding='utf-8')
        with self.assertRaisesRegex(ValueError, r'core-decky/component.json.*\.\./escape'):
            catalog.generate(self.root)
        desc['references']=[]; path.write_text(json.dumps(desc),encoding='utf-8')
        modelpath=self.root/'devices/onexplayer/oxp3.toon'
        model=catalog.identity.common.toon_format.loads(modelpath.read_text(encoding='utf-8'),strict=True)
        model['catalog_components'].append('plugin:missing')
        model_tests.IdentityTests.save(self,modelpath,model)
        with self.assertRaisesRegex(ValueError,'Unknown or invalid model'): catalog.generate(self.root)

if __name__ == '__main__': unittest.main()
