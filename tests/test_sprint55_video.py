from unittest.mock import Mock, patch

import pytest

from nexus import office_ops, qa, youtube_studio as yt
from nexus.state import Blocked

TOPIC = '로컬 AI의 장점과 한계'
FIRST = '로컬 AI의 장점은 자료를 기기에서 처리해 외부 전송을 줄이는 것입니다. 기기에서 직접 처리하는 만큼 내부 자료도 관리하기 쉽습니다. '
SECOND = '다만 이 방식은 메모리와 연산 장비가 필요합니다. 기기의 성능이 부족하면 처리 시간도 길어집니다. 운영할 때는 장비도 함께 검토해야 합니다.'
FIXED = SECOND.replace('다만 이 방식은', '이 방식의 한계는')
SOURCES = [dict(citation=1, content=FIRST), dict(citation=2, content=FIXED)]


def sample():
    return dict(title=TOPIC, hook='로컬 AI의 장점은 무엇이고 도입 시 어떤 조건을 먼저 확인해야 할까요?',
                outro='운영할 때는 자료와 장비를 함께 확인하고 실제 업무에 필요한 조건을 먼저 따져 보는 일이 중요합니다.',
                description='로컬 AI의 적용 범위와 운영 환경을 자료에 근거해 구체적으로 소개하고 장비의 한계도 살펴봅니다.',
                tags=['기기','한계','자료','운영','장비'], scenes=[
                    dict(heading='장점',narration=FIRST,citation=1),
                    dict(heading='장비',narration=SECOND,citation=2)])


def test_s54_missing_concept_only_repairs_related_scene():
    result = sample()
    failures = yt._script_failures(result,SOURCES,TOPIC,45)
    assert any('2번 장면' in reason and '한계' in reason for reason in failures)
    with patch.object(yt.local_ai,'chat_json',return_value={'scenes':[
            {'index':1,'narration':'다른 장면을 덮어쓰면 안 됩니다'},
            {'index':2,'narration':FIXED}]}) as ask:
        fixed = yt._repair_scene_texts(Mock(),task_id='t',model='local',result=result,
                                      sources=SOURCES,topic=TOPIC,target_seconds=45,failures=failures)
    assert fixed['scenes'][0] == result['scenes'][0]
    assert fixed['scenes'][1]['narration'] == FIXED
    assert '한계' in ask.call_args.kwargs['user']
    assert qa.video_topic_ok(TOPIC, fixed['scenes'])
    assert not yt._script_failures(fixed, SOURCES, TOPIC, 45)


def test_range_and_measured_time():
    assert office_ops.video_duration('30~60초 분량의 영상') == (30,60,45)
    assert office_ops.video_duration('55~75초 분량') == (55,75,65)
    with pytest.raises(Blocked):
        office_ops.video_duration('60~30초 분량')
    assert yt._duration_ok(49,45,(30,60))
    assert not yt._duration_ok(58,45,(30,60))
    assert not yt._duration_ok(46,45,(44,45))


def test_unsupported_number_is_still_rejected():
    result = sample()
    result['scenes'][1]['narration'] = FIXED + ' 98%입니다.'
    assert any('수치' in r for r in yt._script_failures(result,SOURCES,TOPIC,45))
