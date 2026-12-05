import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from bss_reader import ObservationError
from bss_session import register_confirmed_session


class PrivateSessionRegistrationTests(unittest.TestCase):
    def test_confirmation_changes_session_and_preserves_unrelated_settings(self):
        session={'pid':123,'account':'player','job_id':'new-job'}
        original={'account':'old','private_server_job_id':'old-job','private_server_only':True,
                  'purchase_goals':[{'enabled':False}], 'private_server_url':'private-link',
                  'custom':{'nested':[1,2,3]}}
        with tempfile.TemporaryDirectory() as folder:
            config=Path(folder)/'config.json';config.write_text(json.dumps(original),encoding='utf-8')
            probe=Mock(return_value=dict(session))
            self.assertEqual(register_confirmed_session(session,config,probe),session)
            saved=json.loads(config.read_text(encoding='utf-8'))
            self.assertEqual(saved['account'],'player')
            self.assertEqual(saved['private_server_job_id'],'new-job')
            self.assertTrue(saved['private_server_only'])
            self.assertEqual(saved['private_server_confirmation_source'],'user')
            for key in ('purchase_goals','private_server_url','custom'):
                self.assertEqual(saved[key],original[key])
            probe.assert_called_once_with(123)

    def test_changed_account_process_or_job_never_overwrites_registration(self):
        expected={'pid':123,'account':'player','job_id':'job'}
        for key,replacement in [('pid',456),('account','other'),('job_id','other-job')]:
            with self.subTest(key=key),tempfile.TemporaryDirectory() as folder:
                config=Path(folder)/'config.json';config.write_text('{"original": true}',encoding='utf-8')
                before=config.read_bytes()
                with self.assertRaises(ObservationError):
                    register_confirmed_session(expected,config,lambda pid:dict(expected,**{key:replacement}))
                self.assertEqual(config.read_bytes(),before)


if __name__=='__main__':unittest.main()
