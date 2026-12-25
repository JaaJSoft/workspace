"""The API follows its standard (``.claude/rules/backend/api.md``).

Every endpoint does, so there is no list of exceptions: what breaks a rule is
fixed, never recorded.
"""

from django.test import TestCase

from .api_standard import find_gaps

ADVICE = {
    "namespace": (
        "the first segment after /api/v1 is the module, or one of the root "
        "resources the standard names"
    ),
    "path parameter": (
        "the resource a path addresses is {uuid}, a parent before it is "
        "{<resource>_uuid}"
    ),
    "nesting": (
        "one parent at most: a resource with its own uuid is read, updated and "
        "deleted without its ancestors in the path"
    ),
    "path vocabulary": (
        "no verb for what the HTTP method says; a lot is /batch, the available "
        "actions are /available-actions, a search is the q filter of the list"
    ),
    "query parameter": (
        "q for a search, limit and offset for a page, the bare name for a "
        "relation, <field>_after and <field>_before for a range, include_x "
        "rather than show_x"
    ),
    "update without PATCH": "an updatable resource takes PATCH; PUT only next to it",
    "schema complaint": (
        "declare a serializer for the request and the response; the OpenAPI "
        "schema generates without a warning"
    ),
    "query parameter read by hand": (
        "a filter is declared in the module's FilterSet, any other query "
        "parameter is read through a serializer"
    ),
    "error without a body": (
        "raise NotFound, PermissionDenied or ValidationError: every error has "
        'a {"detail": ...} body'
    ),
    "error under another key": 'an error is {"detail": ...}, never {"error": ...}',
    "another paginator": (
        "a list answers through ListPagination of workspace/common/pagination.py"
    ),
}


class ApiStandardTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.gaps = find_gaps()

    def test_every_rule_checked_has_its_advice(self):
        self.assertLessEqual(set(self.gaps), set(ADVICE))

    def test_nothing_departs_from_the_standard(self):
        for rule, advice in ADVICE.items():
            with self.subTest(rule=rule):
                found = sorted(self.gaps.get(rule, set()))
                self.assertFalse(
                    found, f"Against the API standard ({rule}): {advice}. {found}"
                )
