"""Read the current session and save a user's explicit private-server confirmation.

Job IDs identify sessions; they do not prove server ownership or privacy.
"""
import json
import time
import uuid

from bss_macro import CONFIG
from bss_reader import Reader, ObservationError
from kl_atomic import write_text
import kl_coordinates as coord


def read_session(pid=None):
    pid = pid or coord.find_pid()
    reader = Reader(pid)
    try:
        reader.assert_place()
        account = reader.tree.name(reader.player())
        job = reader.proc.string(reader.tree.model+reader.off('DataModel','JobId'))
        try:
            uuid.UUID(job)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ObservationError('현재 서버 번호를 확인하지 못했습니다. 접속 완료 후 다시 눌러주세요.') from exc
        if not account:
            raise ObservationError('현재 계정을 확인하지 못했습니다.')
        reader.assert_place()
        return {'pid':pid, 'account':account, 'job_id':job}
    finally:
        reader.close()


def register_confirmed_session(expected, config=CONFIG, probe=read_session):
    """Call only after the user confirms the displayed session is their server."""
    current = probe(expected['pid'])
    if any(current[key] != expected[key] for key in ('pid','account','job_id')):
        raise ObservationError('확인하는 동안 계정이나 서버가 바뀌었습니다. 다시 확인해주세요.')
    settings = json.loads(config.read_text(encoding='utf-8'))
    settings.update(account=current['account'], private_server_only=True,
                    private_server_job_id=current['job_id'],
                    private_server_confirmation_source='user',
                    private_server_confirmed_at=time.time())
    write_text(config, json.dumps(settings,ensure_ascii=False,indent=2)+'\n')
    return current
