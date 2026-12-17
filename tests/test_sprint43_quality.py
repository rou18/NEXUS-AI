import time
from zipfile import ZipFile
import pytest
from nexus import business, delivery, organization, investing
from nexus.state import Store, Blocked


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path/'state')
    try:
        yield s
    finally:
        s.close()


def test_manifest_matches_archived_bytes(tmp_path, monkeypatch):
    src=tmp_path/'README.md'
    src.write_text('reviewed')
    write=ZipFile.write
    def changed(self,*args,**kwargs):
        src.write_text('changed')
        return write(self,*args,**kwargs)
    monkeypatch.setattr(ZipFile,'write',changed)
    with pytest.raises(Blocked):
        delivery._package(tmp_path,tmp_path/'x.zip',['README.md'])


def test_manual_must_name_real_entrypoint():
    from nexus.delivery_assets import check_file_report as check
    assert not check.manual_ok('python -m folder_stats .\npython -m unittest discover -s tests')
    assert check.manual_ok('python analyzer.py . --format json\npython -m unittest discover -s tests')


def test_verified_lookup_filters_before_limit(store):
    for i,ok in enumerate([True,False,False]):
        organization.share_memory(store,scope='team:T3',name=f'exp-article-{i}',
            value={'verified':ok,'applies_when':['article']},source='review')
    result=organization.search_shared_memory(store,scope='team:T3',prefix='exp-article-',verified_only=True,limit=1)
    assert len(result)==1 and result[0]['name']=='exp-article-0'


def test_literal_scope_prefix(store):
    organization.share_memory(store,scope='team:T3',name='exp-X',value='test',source='review')
    assert not organization.search_shared_memory(store,scope='team:T3',prefix='exp-_')


def test_flat_prices_are_not_free(store):
    r=business.run_quant_backtest(store,project_id='audit',task_id='sim',asset_symbol='SIM',
        price_series=[100]*100,strategy_params={'strategy':'buy_and_hold'})
    assert r['backtest_summary']['total_return_pct'] < 0


@pytest.mark.parametrize('prices',[[0]*100,[float('nan')]*100,[-1]*100])
def test_invalid_prices_blocked(prices):
    with pytest.raises(Blocked):
        investing.backtest(prices,strategy='buy_and_hold')


def test_unknown_strategy_never_becomes_buy_hold():
    with pytest.raises(Blocked):
        investing.backtest([1]*80,strategy='invalid')


def test_no_same_bar_trades():
    with pytest.raises(Blocked):
        investing.backtest([1]*80,execution_lag=0)


def test_verified_repairs_are_contract_bound(store):
    contract=delivery.CONTRACTS['cli-app']
    proof={'passed':True,'sha256':'a'*64,'checks':[{'name':'sibling_log','ok':True}]}
    attempts=[{'acceptance':{'checks':[{'name':'sibling_log','ok':False}]}},
              {'acceptance':proof,'qa_acceptance':proof,'qa':{'approved':True}}]
    assert not delivery.repair_lessons(store,'cli-app',contract)
    delivery.remember_repairs(store,'deliver:test','cli-app',contract,attempts)
    assert not delivery.repair_lessons(store,'cli-app',contract)
    store.event('deliver:test','delivery_isolation',dict(kind='cli-app',sha256='a'*64,passed=True,checks=1))
    store.event('deliver:test','delivery_isolation',dict(kind='cli-app',sha256='a'*64,passed=True,checks=1))
    delivery.remember_repairs(store,'deliver:test','cli-app',contract,attempts)
    assert delivery.repair_lessons(store,'cli-app',contract)==['sibling_log']
    assert not delivery.repair_lessons(store,'web-app',delivery.CONTRACTS['web-app'])
    assert not delivery.repair_lessons(store,'cli-app',dict(contract,features=['changed']))
