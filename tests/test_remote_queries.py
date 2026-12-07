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


ENTRIES_IDX = """IDCODE, HEADER, ACCESSION DATE, COMPOUND, SOURCE, AUTHOR LIST, RESOLUTION, EXPERIMENT TYPE (IF NOT X-RAY)
------------, ------, -----------, ---------, ------, -----------, ----------, -------------------------------
100D\tDNA-RNA HYBRID\t12/05/94\tCOMPOUND\t\tBan, C.\t1.9\tX-RAY DIFFRACTION
10IB\tHYDROLASE\t05/01/26\tCOMPOUND\t\tDoe, J.\t2.0\tX-RAY DIFFRACTION
"""
RESOLU_IDX = """ PROTEIN DATA BANK RESOLUTION INDEX

IDCODE       RESOLUTION
------  -    ----------
100D\t;\t1.9
10IB\t;\t2.0
"""
SEQRES = ">100d_A mol:na length:10  DNA\nCCGGCGCCGG\n>10ib_A mol:protein length:3  P\nMKV\n"
ENTRIES_TYPE = "100d\tnuc\tdiffraction\n10ib\tprot\tdiffraction\n"


def _write_index(path, file_type, content):
    import gzip as gz
    if file_type == 'seqres':
        with gz.open(path, 'wt') as f:
            f.write(content)
    else:
        path.write_text(content)
    return path


@pytest.mark.parametrize('file_type, content', [
    ('entries', ENTRIES_IDX), ('resolution', RESOLU_IDX), ('seqres', SEQRES), ('entries_type', ENTRIES_TYPE),
])
def test_read_entry_ids(tmp_path, file_type, content):
    from localpdb.PDBDownloader import read_entry_ids
    fn = _write_index(tmp_path / f'{file_type}.txt', file_type, content)
    assert read_entry_ids(fn, file_type) == {'100d', '10ib'}


def _mock_status(added, obsolete):
    def mock_get(url, timeout=None):
        assert '//' not in url.split('://')[1]  # RCSB (S3) returns 404 for double slashes
        if url.endswith('/added.pdb'):
            return MockResponse(text=''.join(f'{i}\n' for i in added))
        if url.endswith('/obsolete.pdb'):
            return MockResponse(text=''.join(f'{i}\n' for i in obsolete))
        return MockResponse(status_code=404)
    return mock_get


@pytest.mark.parametrize('file_type, content', [
    ('entries', ENTRIES_IDX), ('resolution', RESOLU_IDX), ('seqres', SEQRES), ('entries_type', ENTRIES_TYPE),
])
@pytest.mark.parametrize('added, obsolete, expected', [
    (['10ib'], ['9gz3'], True),  # file reflects the release
    (['10ib', '10kd'], [], False),  # stale file: entry added in this release is missing
    (['10ib'], ['100d'], False),  # stale file: entry obsoleted in this release is still listed
])
def test_index_file_verified_by_content_when_timestamp_differs(tmp_path, monkeypatch, file_type, content,
                                                                added, obsolete, expected):
    import os
    import time
    version = 20261127
    (tmp_path / 'data' / str(version)).mkdir(parents=True)
    fn = _write_index(tmp_path / 'data' / str(version) / f'pdb_{file_type}.txt', file_type, content)
    upload_time = time.mktime((2026, 12, 1, 23, 2, 48, 0, 0, -1))  # RCSB: upload time, not the release date
    os.utime(fn, (upload_time, upload_time))
    monkeypatch.setattr(requests, 'get', _mock_status(added, obsolete))

    pdbd = PDBDownloader(db_path=tmp_path, version=version, config=load_remote_source('rcsb'))
    try:
        assert pdbd._PDBDownloader__verify_index_file(str(fn), file_type) == expected
    finally:
        pdbd.remove_lock()


def test_index_file_verified_by_timestamp_without_requests(tmp_path, monkeypatch):
    import os
    import time
    version = 20261127
    (tmp_path / 'data' / str(version)).mkdir(parents=True)
    fn = _write_index(tmp_path / 'data' / str(version) / 'pdb_entries_type.txt', 'entries_type', ENTRIES_TYPE)
    release_time = time.mktime((2026, 11, 27, 17, 5, 17, 0, 0, -1))  # PDBe / PDBj keep the release date
    os.utime(fn, (release_time, release_time))

    def fail(*args, **kwargs):
        raise AssertionError('content check should not run when the timestamp matches')
    monkeypatch.setattr(requests, 'get', fail)

    pdbd = PDBDownloader(db_path=tmp_path, version=version, config=load_remote_source('pdbe'))
    try:
        assert pdbd._PDBDownloader__verify_index_file(str(fn), 'entries_type')
    finally:
        pdbd.remove_lock()


@pytest.mark.parametrize('mirror', ['rcsb', 'pdbe', 'pdbj'])
def test_download_urls_have_no_double_slashes(tmp_path, mirror):
    pdbd = PDBDownloader(db_path=tmp_path, version=20261127, config=load_remote_source(mirror))
    try:
        gen = pdbd._PDBDownloader__gen__url
        for url in [gen(t) for t in ['entries', 'entries_type', 'bundles', 'resolution', 'seqres']] + \
                   [gen(t, version=20261127) for t in ['added', 'modified', 'obsolete']]:
            assert '//' not in url.split('://')[1], url
    finally:
        pdbd.remove_lock()
