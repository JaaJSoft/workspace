"""The places where the API does not follow its standard yet.

Each entry is a debt, not an exemption: a module brought in line removes its
own, and ``test_api_standard`` fails on an entry that is no longer a gap, so
the list only gets shorter. Nothing is ever added here to get a new endpoint
through."""

KNOWN_GAPS = {
    "another paginator": {
        "chat/services/message_lists.py",
    },
    "schema complaint": {
        "enum kind",
        "enum on_conflict",
        "enum status",
        "enum type",
        "operationId api_v1_settings_retrieve",
    },
}
