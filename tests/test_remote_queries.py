"""
Offline tests for the remote queries (PDB status listing over HTTP(S) and RCSB GraphQL batching)
"""
import pytest
import requests
from localpdb import PDBVersioneer
from localpdb.PDBDownloader import GRAPHQL_MAX_ENTRIES, PDBDownloader, chunks, query_major_revisions, query_versions
from localpdb.utils.config import load_remote_source

STATUS_LISTING = """<html><body>
<a href="../">Parent Directory</a>
<a href="20070425/">20070425</a>
<a href="20261120/">20261120</a>
<a href="20261127/">20261127</a>
<a href="latest/">latest</a>
</body></html>"""


class MockResponse:
    def __init__(self, text='', json_data=None, status_code=200):
        self.text = text
        self._json = json_data
        self.status_code = status_code

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f'{self.status_code} error')


@pytest.mark.parametrize('mirror, expected_url', [
    ('rcsb', 'https://files.rcsb.org/pub/pdb/data/status/'),
    ('pdbe', 'http://ftp.ebi.ac.uk/pub/databases/pdb/data/status/'),
    ('pdbj', 'http://ftp.pdbj.org/pub/pdb/data/status/'),
])
def test_remote_versions_from_http_listing(tmp_path, monkeypatch, mirror, expected_url):
    requested = []

    def mock_get(url, timeout=None):
        requested.append(url)
        return MockResponse(text=STATUS_LISTING)

    monkeypatch.setattr(requests, 'get', mock_get)
    pdbv = PDBVersioneer(db_path=tmp_path, config=load_remote_source(mirror))

    assert pdbv.remote_pdb_versions == [20070425, 20261120, 20261127]
    assert pdbv.current_remote_version == 20261127
    assert requested[0] == expected_url


def test_remote_versions_empty_listing(tmp_path, monkeypatch):
    monkeypatch.setattr(requests, 'get', lambda url, timeout=None: MockResponse(text='<html></html>'))
    pdbv = PDBVersioneer(db_path=tmp_path, config=load_remote_source('rcsb'))
    with pytest.raises(ValueError):
        pdbv.remote_pdb_versions


def test_remote_versions_http_error(tmp_path, monkeypatch):
    monkeypatch.setattr(requests, 'get', lambda url, timeout=None: MockResponse(status_code=404))
    pdbv = PDBVersioneer(db_path=tmp_path, config=load_remote_source('rcsb'))
    with pytest.raises(requests.exceptions.RequestException):
        pdbv.remote_pdb_versions


def test_chunks():
    assert list(chunks([], 3)) == []
    assert list(chunks(range(7), 3)) == [[0, 1, 2], [3, 4, 5], [6]]


def _mock_graphql(calls):
    def mock_post(url, json=None, timeout=None):
        ids = __import__('json').loads(json['query'].split('entry_ids: ')[1].split(')')[0])
        calls.append(len(ids))
        if len(ids) > GRAPHQL_MAX_ENTRIES:  # current behaviour of the RCSB Data API
            return MockResponse(json_data={'data': {'entries': None},
                                           'errors': [{'message': "Input 'entry_ids' exceeds maximum allowed size"}]})
        history = [{'major_revision': 1, 'minor_revision': 0, 'revision_date': '2026-11-25T00:00:00Z'},
                   {'major_revision': 2, 'minor_revision': 0, 'revision_date': '2026-12-02T00:00:00Z'}]
        return MockResponse(json_data={'data': {'entries': [
            {'rcsb_id': pdb_id.upper(), 'pdbx_audit_revision_history': history} for pdb_id in ids]}})
    return mock_post


def test_query_versions_in_batches(monkeypatch):
    calls = []
    monkeypatch.setattr(requests, 'post', _mock_graphql(calls))
    entries = [f'{i:04d}' for i in range(2500)]

    version_info = {}
    for batch in chunks(entries, GRAPHQL_MAX_ENTRIES):
        version_info.update(query_versions(batch))

    assert calls == [1000, 1000, 500]
    assert len(version_info) == 2500
    assert version_info['0000'] == '2.0'


def test_query_versions_raises_on_api_error(monkeypatch):
    monkeypatch.setattr(requests, 'post', _mock_graphql([]))
    with pytest.raises(requests.exceptions.RequestException):
        query_versions([f'{i:04d}' for i in range(GRAPHQL_MAX_ENTRIES + 1)])


def test_query_major_revisions(monkeypatch):
    monkeypatch.setattr(requests, 'post', _mock_graphql([]))
    # revision dated 2026-12-02 belongs to the PDB version 5 days earlier (see convert_iso_date)
    assert query_major_revisions(['1abc'], min_version=20261127, max_version=20261127) == {'1abc': 20261127}


@pytest.mark.parametrize('n_modified, expected_calls', [
    (0, []),  # used to fail: np.array_split(..., len(entries) % 100) with 0 sections
    (300, [300]),  # used to be split into 0 sections as 300 % 100 == 0
    (2345, [1000, 1000, 345]),  # used to be sent as 45 chunks of ~52 entries, now never above the API limit
])
def test_fetch_major_revisions_batches(tmp_path, monkeypatch, n_modified, expected_calls):
    calls = []
    monkeypatch.setattr(requests, 'post', _mock_graphql(calls))
    version = 20261127
    (tmp_path / 'data' / str(version)).mkdir(parents=True)
    (tmp_path / 'data' / str(version) / 'modified.txt').write_text(''.join(f'{i:04d}\n' for i in range(n_modified)))

    pdbd = PDBDownloader(db_path=tmp_path, version=version, config=load_remote_source('rcsb'))
    modified_dict, status = pdbd.fetch_major_revisions()

    assert status
    assert calls == expected_calls
    assert len(modified_dict) == n_modified
