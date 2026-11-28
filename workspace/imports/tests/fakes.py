"""A scripted provider for service/API tests: no network, fully observable."""

from contextlib import contextmanager
from io import BytesIO

from workspace.imports.providers.base import (
    KIND_CONTACTS,
    KIND_FILES,
    AuthenticationFailed,
    ConnectionFailed,
    LoginFlowStart,
    Provider,
    RemoteAddressBook,
    RemoteEntry,
    RemoteNotFound,
    RemoteTag,
)
from workspace.imports.providers.registry import provider_registry


class FakeFileSource:
    ROOT_PATH = "/"

    def __init__(self, tree, *, contents=None, fail_list=(), fail_open=()):
        self._tree = tree
        self._contents = contents or {}
        self.fail_list = set(fail_list)
        self.fail_open = set(fail_open)
        self.closed = False
        self.opened = []

    def close(self):
        self.closed = True

    def list_dir(self, path):
        """``_tree`` maps a folder's path to its entries."""
        if path in self.fail_list:
            raise ConnectionFailed(f"cannot list {path}")
        yield from self._tree.get(path, [])

    @contextmanager
    def open(self, entry):
        """``opened``, ``fail_open`` and ``_contents`` go by path."""
        self.opened.append(entry.path)
        if entry.path in self.fail_open:
            raise RemoteNotFound(f"{entry.path} vanished")
        yield BytesIO(
            self._contents.get(entry.path, b"content of " + entry.name.encode())
        )


class FakeMetadataSource:
    def __init__(self, favorites, tags, *, fail=None):
        self._favorites = favorites
        self._tags = tags
        self.fail = fail
        self.closed = False
        self.tagged_calls = []

    def close(self):
        self.closed = True

    def favorites(self):
        if self.fail == "favorites":
            raise ConnectionFailed("cannot read favorites")
        yield from self._favorites

    def tags(self):
        """``_tags`` is a list of ``(id, name, [entry ids])``."""
        if self.fail == "tags":
            raise ConnectionFailed("cannot read tags")
        for tag_id, name, _entries in self._tags:
            yield RemoteTag(id=tag_id, name=name)

    def tagged(self, tag_id):
        self.tagged_calls.append(tag_id)
        if self.fail == f"tagged:{tag_id}":
            raise ConnectionFailed(f"cannot read tag {tag_id}")
        for known_id, _name, entries in self._tags:
            if known_id == tag_id:
                yield from entries


class FakeContactSource:
    def __init__(
        self, books, cards, *, photos=None, fail_refs=(), fail_fetch=(), vanished=()
    ):
        self._books = books
        self._cards = cards
        self._photos = photos or {}
        self.fail_refs = set(fail_refs)
        self.fail_fetch = set(fail_fetch)
        self.vanished = set(vanished)
        self.closed = False
        self.fetch_calls = []
        self.photo_calls = []

    def close(self):
        self.closed = True

    def address_books(self):
        yield from self._books

    def card_refs(self, book_id):
        if book_id in self.fail_refs:
            raise ConnectionFailed(f"cannot list {book_id}")
        for card in self._cards.get(book_id, []):
            yield card.id, card.etag

    def fetch_cards(self, book_id, card_ids):
        self.fetch_calls.append(list(card_ids))
        if self.fail_fetch & set(card_ids):
            raise ConnectionFailed("cannot fetch")
        wanted = set(card_ids) - self.vanished
        for card in self._cards.get(book_id, []):
            if card.id in wanted:
                yield card

    def fetch_photo(self, url):
        self.photo_calls.append(url)
        return self._photos.get(url)


class FakeProvider(Provider):
    slug = "fake"
    name = "Fake cloud"
    login_flow = True
    kinds = frozenset({KIND_FILES, KIND_CONTACTS})

    def __init__(self):
        self.reset()

    def reset(self):
        self.valid_secret = "good"
        self.test_calls = 0
        self.last_source = None
        self.last_metadata = None
        # None until a test opts in, so the metadata phase stays a no-op for
        # every test that only cares about the copy.
        self.favorites = None
        self.tags = []
        self.fail_metadata = None
        self.contents = {}
        self.fail_list = set()
        self.fail_open = set()
        self.capabilities = {"kinds": ["files"], "quota_used": 42}
        self.last_contacts = None
        self.books = [RemoteAddressBook(id="/contacts", name="Contacts")]
        self.cards = {}
        self.photos = {}
        self.fail_refs = set()
        self.fail_fetch = set()
        self.vanished = set()
        self.login_flow_start = LoginFlowStart(
            login_url="https://cloud.example.org/login/v2/flow/approve-me",
            poll_endpoint="https://cloud.example.org/login/v2/poll",
            poll_token="poll-token-never-shown",
        )
        # None while the user has not approved; a LoginFlowGrant once they did.
        self.login_flow_grant = None
        self.login_flow_error = None
        self.login_flow_starts = []
        self.login_flow_polls = []
        self.tree = {
            "/": [
                RemoteEntry(id="/b.txt", name="b.txt", is_dir=False, size=2),
                RemoteEntry(id="/Zeta", name="Zeta", is_dir=True),
                RemoteEntry(id="/alpha", name="alpha", is_dir=True),
                RemoteEntry(id="/A.txt", name="A.txt", is_dir=False, size=1),
            ],
            "/alpha": [
                RemoteEntry(id="/alpha/deep.txt", name="deep.txt", is_dir=False)
            ],
        }

    def normalize_base_url(self, url, username):
        return url.rstrip("/") + "/dav"

    def test_connection(self, connection):
        self.test_calls += 1
        if connection.get_secret() != self.valid_secret:
            raise AuthenticationFailed("bad secret")
        return dict(self.capabilities)

    def file_source(self, connection):
        self.last_source = FakeFileSource(
            self.tree,
            contents=self.contents,
            fail_list=self.fail_list,
            fail_open=self.fail_open,
        )
        return self.last_source

    def file_metadata_source(self, connection):
        if self.favorites is None and not self.tags:
            return None
        self.last_metadata = FakeMetadataSource(
            self.favorites or [], self.tags, fail=self.fail_metadata
        )
        return self.last_metadata

    def start_login_flow(self, base_url):
        self.login_flow_starts.append(base_url)
        if self.login_flow_error:
            raise self.login_flow_error
        return self.login_flow_start

    def poll_login_flow(self, base_url, poll_endpoint, poll_token):
        self.login_flow_polls.append((base_url, poll_endpoint, poll_token))
        if self.login_flow_error:
            raise self.login_flow_error
        return self.login_flow_grant

    def contact_source(self, connection):
        self.last_contacts = FakeContactSource(
            self.books,
            self.cards,
            photos=self.photos,
            fail_refs=self.fail_refs,
            fail_fetch=self.fail_fetch,
            vanished=self.vanished,
        )
        return self.last_contacts


def fake_provider():
    provider = provider_registry.get(FakeProvider.slug)
    if provider is None:
        provider = FakeProvider()
        provider_registry.register(provider)
    provider.reset()
    return provider
