"""Offline distribution tests: no GitHub mutations, login or game input."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import bss_update as update
import bss_publish as publish
import bss_github as github
from bss_install_lock import InstallationLock,InstallationBusy
from package_bss_friend import update_archive,friend_config,SOURCES


def archive(folder,files=None,extra=None):
    files=files or {'bss_macro.py':b'new macro','bss_token_policy.py':b'new policy'}
    path=Path(folder)/'update.zip'
    manifest={n:hashlib.sha256(v).hexdigest() for n,v in files.items()}
    with zipfile.ZipFile(path,'w') as z:
        for n,data in files.items():z.writestr(n,data)
        for n,data in (extra or {}).items():z.writestr(n,data)
        z.writestr('update_manifest.json',json.dumps(manifest))
    return path


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.root=self.base/'install';self.root.mkdir()

    def test_settings_license_and_journal_stay_identical_after_update(self):
        protected={'bss_config.json':'my settings','license.key':'my license','artifacts/bss/purchase.json':'pending',
                   'compat_profiles/version-custom.json':'own build','bss_distribution.json':'own repo'}
        for name,data in protected.items():
            path=self.root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(data)
        (self.root/'bss_macro.py').write_text('old')
        saved=update.apply_archive(archive(self.base),self.root,lock=False,release={'tag':'v2'})
        for name,data in protected.items():self.assertEqual((self.root/name).read_text(),data)
        self.assertEqual((saved/'bss_macro.py').read_text(),'old')
        self.assertEqual((self.root/'bss_macro.py').read_text(),'new macro')
        self.assertEqual(json.loads((self.root/update.STATE).read_text())['tag'],'v2')

    def test_invalid_path_or_protected_payload_never_changes_installation(self):
        for name in ('../outside.py','C:/outside.py','x\\y.py','CON.py','a. /x.py','/x.py',
                     'bss_config.json','LICENSE.key','artifacts/status.json','compat_profiles/build.json',
                     'tools/github/gh.exe','bss_distribution.json','bss_installed_release.json'):
            with self.subTest(name=name):
                with self.assertRaises(github.DistributionError):
                    update.apply_archive(archive(self.base,{name:b'bad'}),self.root,lock=False)
                self.assertFalse((self.root/'bss_macro.py').exists())

    def test_tampered_or_unlisted_zip_member_is_rejected(self):
        path=archive(self.base,extra={'secret.py':b'bad'})
        with self.assertRaises(github.DistributionError):update.validate_archive(path,self.root)
        path=self.base/'tampered.zip'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('bss_macro.py','changed');z.writestr('update_manifest.json',json.dumps({'bss_macro.py':'0'*64}))
        with self.assertRaises(github.DistributionError):update.apply_archive(path,self.root,lock=False)

    def test_case_collision_parent_collision_and_symlink_are_rejected(self):
        for files in ({'a.py':b'a','A.py':b'a'},{'a.py':b'a','a.py/b.py':b'b'}):
            with self.assertRaises(github.DistributionError):update.validate_archive(archive(self.base,files),self.root)
        path=self.base/'link.zip';info=zipfile.ZipInfo('bss_macro.py');info.external_attr=0o120777<<16
        with zipfile.ZipFile(path,'w') as z:
            z.writestr(info,'target');z.writestr('update_manifest.json','{}')
        with self.assertRaises(github.DistributionError):update.validate_archive(path,self.root)

    def test_second_file_failure_restores_old_files_and_removes_new_files(self):
        (self.root/'z.py').write_bytes(b'original')
        files={'a.py':b'new','z.py':b'changed'}
        def fail(path,data):
            update.atomic_bytes(path,data)
            if path.name=='z.py':raise OSError('simulated lock')
        with self.assertRaises(github.DistributionError):
            update.apply_archive(archive(self.base,files),self.root,lock=False,replace=fail)
        self.assertFalse((self.root/'a.py').exists())
        self.assertEqual((self.root/'z.py').read_bytes(),b'original')
        journal=next((self.root/'artifacts/bss_updates').glob('backup_*/journal.json'))
        self.assertEqual(json.loads(journal.read_text())['phase'],'rolled_back')

    def test_incomplete_prior_update_blocks_new_install(self):
        journal=self.root/'artifacts/bss_updates/backup_old/journal.json';journal.parent.mkdir(parents=True)
        journal.write_text('{"phase":"prepared"}')
        with self.assertRaises(github.DistributionError):update.apply_archive(archive(self.base),self.root,lock=False)

    def test_previous_version_restore_is_local_and_preserves_settings(self):
        (self.root/'bss_macro.py').write_bytes(b'old')
        (self.root/'bss_config.json').write_bytes(b'mine')
        update.apply_archive(archive(self.base),self.root,lock=False,release={'tag':'v2'})
        with patch('bss_update.gh',side_effect=AssertionError('rollback must work offline')):
            update.restore_previous(self.root,lock=False)
        self.assertEqual((self.root/'bss_macro.py').read_bytes(),b'old')
        self.assertFalse((self.root/'bss_token_policy.py').exists())
        self.assertFalse((self.root/update.STATE).exists())
        self.assertEqual((self.root/'bss_config.json').read_bytes(),b'mine')

    def test_manual_edits_after_update_are_not_destroyed_by_rollback(self):
        update.apply_archive(archive(self.base),self.root,lock=False)
        (self.root/'bss_macro.py').write_bytes(b'friends edits')
        with self.assertRaises(github.DistributionError):update.restore_previous(self.root,lock=False)
        self.assertEqual((self.root/'bss_macro.py').read_bytes(),b'friends edits')

    def test_shared_runtime_readers_block_updater_and_exclusive_blocks_startup(self):
        with InstallationLock(self.root):
            with InstallationLock(self.root):pass
            with self.assertRaises(InstallationBusy):
                with InstallationLock(self.root,exclusive=True):pass
        with InstallationLock(self.root,exclusive=True):
            with self.assertRaises(InstallationBusy):
                with InstallationLock(self.root):pass

    def config(self):
        (self.root/'bss_distribution.json').write_text('{"schema":1,"repository":"owner/repo","private":true}')

    def test_check_and_latest_installed_never_download_or_apply(self):
        self.config();release={'tag_name':'v2','assets':[{'name':'bss_release.json'},{'name':'BeeSwarm_Update.zip'}]}
        with patch('bss_update.gh',return_value=release) as transport,patch('bss_update.apply_archive') as apply:
            self.assertIn('v2',update.update(self.root,check_only=True))
            (self.root/update.STATE).write_text('{"tag":"v2"}')
            self.assertIn('최신',update.update(self.root))
            self.assertEqual(transport.call_count,2);apply.assert_not_called()

    def test_wrong_release_repository_or_hash_never_applies_code(self):
        self.config();blob=archive(self.base).read_bytes()
        for bad in ('repository','digest'):
            def transport(args,root,**kwargs):
                if args[:1]==['api']:return {'tag_name':'v2','assets':[{'name':'bss_release.json'},{'name':'BeeSwarm_Update.zip'}]}
                target=Path(args[args.index('--dir')+1])
                if 'bss_release.json' in args:
                    data={'schema':1,'tag':'v2','repository':'other/repo' if bad=='repository' else 'owner/repo',
                          'update_bytes':len(blob),'update_sha256':'0'*64}
                    (target/'bss_release.json').write_text(json.dumps(data))
                else:(target/'BeeSwarm_Update.zip').write_bytes(blob)
            with patch('bss_update.gh',side_effect=transport),patch('bss_update.apply_archive') as apply:
                with self.assertRaises(github.DistributionError):update.update(self.root)
                apply.assert_not_called()

    def test_new_updater_files_are_in_portable_source_allowlist(self):
        self.assertTrue({'bss_update.py','bss_github.py','bss_install_lock.py','bss_publish.py','bss_distribution.json'}<=set(SOURCES))
        source=self.base/'source';source.mkdir()
        for n in ('bss_update.py','bss_distribution.json','bss_installed_release.json','bss_config.json'):(source/n).write_text('data')
        (source/'tools').mkdir();(source/'tools/README.txt').write_text('existing tools must survive')
        with zipfile.ZipFile(update_archive(source)) as z:
            self.assertIn('bss_update.py',z.namelist())
            self.assertNotIn('bss_distribution.json',z.namelist());self.assertNotIn('bss_installed_release.json',z.namelist())
            self.assertNotIn('tools/README.txt',z.namelist())


class TransportTests(unittest.TestCase):
    def test_public_redirects_only_allow_https_github_hosts(self):
        for url in ('http://github.com/x','https://github.com.evil.invalid/a','https://evil.invalid/a','https://user:pass@github.com/a'):
            with self.assertRaises(github.DistributionError):github.public_url(url)
        self.assertTrue(github.public_url('https://release-assets.githubusercontent.com/a'))

    def test_public_update_download_does_not_use_git_cli_or_login(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'bss_distribution.json').write_text('{"schema":1,"repository":"owner/repo","private":false}')
            blob=archive(root).read_bytes()
            meta={'schema':1,'repository':'owner/repo','tag':'v2','update_sha256':hashlib.sha256(blob).hexdigest(),'update_bytes':len(blob)}
            def download(url,path,limit):
                Path(path).write_bytes(json.dumps(meta).encode() if url.endswith('/bss_release.json') else blob)
            release={'tag_name':'v2','assets':[{'name':'bss_release.json'},{'name':'BeeSwarm_Update.zip'}]}
            with patch('bss_update.public_json',return_value=release),patch('bss_update.download_public',side_effect=download),patch('bss_update.gh',side_effect=AssertionError('No login/CLI allowed')),patch('bss_update.apply_archive',return_value=root/'backup') as apply:
                self.assertIn('완료',update.update(root))
                apply.assert_called_once()

    def test_old_private_flag_for_owner_channel_migrates_without_login(self):
        self.assertTrue(github.anonymous_channel({'repository':github.DEFAULT_REPOSITORY,'private':True}))
        self.assertFalse(github.anonymous_channel({'repository':'other/private','private':True}))

    def test_existing_friend_install_can_bootstrap_without_replacing_any_settings(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/'bss_config.json';p.write_text('personal')
            config=github.configuration(root)
            self.assertEqual(config['repository'],github.DEFAULT_REPOSITORY)
            self.assertEqual(p.read_text(),'personal')
            self.assertFalse((Path(root)/'bss_distribution.json').exists())

    def test_cli_transport_never_embeds_or_inherits_tokens(self):
        fake=SimpleNamespace(returncode=0,stdout='{}')
        with patch('bss_github.cli',return_value='gh.exe'),patch.dict(os.environ,{'GH_TOKEN':'secret','GITHUB_TOKEN':'other'}),patch('bss_github.subprocess.run',return_value=fake) as run:
            github.gh(['api','user'],json_result=True)
            self.assertNotIn('GH_TOKEN',run.call_args.kwargs['env'])
            self.assertNotIn('GITHUB_TOKEN',run.call_args.kwargs['env'])
            self.assertNotIn('secret',str(run.call_args.args))

    def test_failed_test_prevents_packaging_and_publication(self):
        with patch('bss_publish.subprocess.run',return_value=SimpleNamespace(returncode=1)),patch('bss_publish.build') as build:
            with self.assertRaises(github.DistributionError):publish.prepare()
            build.assert_not_called()


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        (self.root/'bss_distribution.json').write_text('{"schema":1,"repository":"owner/repo","private":true}')
        self.source=self.root/'source';self.source.mkdir();(self.source/'bss_macro.py').write_bytes(b'clean source')
        self.assets=self.root/'release';self.assets.mkdir()
        for name in ('BeeSwarm_Full.zip','BeeSwarm_Update.zip','bss_release.json'):(self.assets/name).write_bytes(name.encode())
        self.plan={'schema':1,'tag':'v2026.12.05.123456','repository':'owner/repo','source':str(self.source),
                   'files':{'bss_macro.py':hashlib.sha256(b'clean source').hexdigest()},'tests_passed':True,
                   'asset_hashes':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.assets.iterdir()}}
        self.path=self.assets/'publish_plan.json';self.path.write_text(json.dumps(self.plan))

    def transport(self,args,root,**kwargs):
        if args==['api','user']:return {'login':'owner','id':1}
        if args[:2]==['repo','view']:return {'isPrivate':True,'nameWithOwner':'owner/repo'}
        if args[0]=='api' and '/releases?' in args[1]:
            return [{'tag_name':self.plan['tag'],'draft':True,'assets':[{'name':n,'size':(self.assets/n).stat().st_size,'digest':'sha256:'+d} for n,d in self.plan['asset_hashes'].items()]}]
        if args[0]=='api' and '/releases/tags/' in args[1]:raise AssertionError('Draft lookup must not require a published tag')
        if args[0]=='api' and args[1].endswith('/latest'):return {'tag_name':self.plan['tag'],'draft':False,'html_url':'https://github.com/owner/repo/releases/tag/'+self.plan['tag']}
        return ''

    def test_upload_stays_draft_until_all_asset_digests_are_verified(self):
        with patch('bss_publish.gh',side_effect=self.transport) as transport,patch('bss_publish.git',return_value='abc'),patch('builtins.print'):
            url=publish.publish(self.path,self.root)
        self.assertIn(self.plan['tag'],url)
        args=[call.args[0] for call in transport.call_args_list]
        created=next(i for i,a in enumerate(args) if a[:2]==['release','create'])
        verified=next(i for i,a in enumerate(args) if a[0]=='api' and '/releases?' in a[1])
        published=next(i for i,a in enumerate(args) if a[:2]==['release','edit'])
        self.assertIn('--draft',args[created]);self.assertLess(created,verified);self.assertLess(verified,published)

    def test_public_destination_and_wrong_owner_cannot_publish(self):
        for wrong in ('owner','public'):
            def transport(args,root,**kwargs):
                if args==['api','user']:return {'login':'someone' if wrong=='owner' else 'owner','id':1}
                return {'isPrivate':False}
            with patch('bss_publish.gh',side_effect=transport),patch('bss_publish.git') as git:
                with self.assertRaises(github.DistributionError):publish.publish(self.path,self.root)
                git.assert_not_called()

    def test_modified_prepared_source_is_not_uploaded(self):
        (self.source/'bss_macro.py').write_bytes(b'edited after tests')
        with patch('bss_publish.gh') as transport:
            with self.assertRaises(github.DistributionError):publish.publish(self.path,self.root)
            transport.assert_not_called()

    def test_failed_uploaded_digest_never_publishes_draft(self):
        base=self.transport
        def transport(args,root,**kwargs):
            result=base(args,root,**kwargs)
            if args[0]=='api' and '/releases?' in args[1]:result[0]['assets'][0]['digest']='sha256:'+'0'*64
            return result
        with patch('bss_publish.gh',side_effect=transport) as send,patch('bss_publish.git',return_value='abc'):
            with self.assertRaises(github.DistributionError):publish.publish(self.path,self.root)
        self.assertFalse(any(call.args[0][:2]==['release','edit'] for call in send.call_args_list))

    def test_public_publish_requires_explicit_public_configuration(self):
        (self.root/'bss_distribution.json').write_text('{"schema":1,"repository":"owner/repo","private":false}')
        base=self.transport
        def transport(args,root,**kwargs):
            if args[:2]==['repo','view']:return {'isPrivate':False,'nameWithOwner':'owner/repo'}
            return base(args,root,**kwargs)
        with patch('bss_publish.gh',side_effect=transport) as send,patch('bss_publish.git',return_value='abc'),patch('builtins.print'):
            self.assertIn(self.plan['tag'],publish.publish(self.path,self.root))
        self.assertFalse(any(call.args[0][:2]==['repo','edit'] for call in send.call_args_list))


if __name__=='__main__':unittest.main()
