from golemcpp.golem import safe_part
from golemcpp.golem.lock_built_digest import declare
from golemcpp.golem.lock_built_digest import digest_record
from golemcpp.golem.lock_built_digest import drop_not_in_built


def test_an_object_declares_only_the_fields_it_recorded():
    # A field an object records sometimes is declared when it is there, so the
    # block answers for what a reader can see beside it.
    assert declare({"location": "@d", "link": "shared"}, ("location", "regex")) == {
        "location": "@d",
        "link": "shared",
        "not_in_built": ["location"],
    }


def test_an_object_recording_none_of_them_declares_nothing():
    # An empty block would say there is something to skip.
    assert declare({"link": "shared"}, ("location",)) == {"link": "shared"}


def test_a_digest_reads_a_record_without_what_it_declares():
    read = drop_not_in_built(
        {"location": "@d", "link": "shared", "not_in_built": ["location"]}
    )

    assert read == {"link": "shared"}


def test_a_declaration_reaches_every_depth():
    # A declaration sits wherever the fields it names do, therefore the entries
    # of a lock below declare their own.
    read = drop_not_in_built(
        {
            "resolved": {"locator": "/srv/d", "kind": "directory"},
            "lock": {
                "entries": [
                    {"id": "aaaa", "locator": "/srv/e", "not_in_built": ["locator"]}
                ]
            },
            "not_in_built": ["resolved"],
        }
    )

    assert read == {"lock": {"entries": [{"id": "aaaa"}]}}


def test_a_record_declaring_nothing_is_read_whole():
    record = {"link": "shared", "options": {"tracing": "on"}, "targets": ["a", "b"]}

    assert drop_not_in_built(record) == record


def test_the_same_record_written_in_another_order_names_one_build():
    first = {"request": {"link": "shared"}, "resolved": {"kind": "git"}}
    second = {"resolved": {"kind": "git"}, "request": {"link": "shared"}}

    assert digest_record(first) == digest_record(second)


def test_a_record_differing_in_what_it_declares_names_one_build():
    held = digest_record({"link": "shared", "locator": "https://host/d.git"})
    declared = digest_record(
        {"link": "shared", "locator": "https://host/d.git", "not_in_built": ["locator"]}
    )
    elsewhere = digest_record(
        {"link": "shared", "locator": "ssh://host/d.git", "not_in_built": ["locator"]}
    )

    assert declared == elsewhere
    assert declared != held


def test_a_record_differing_in_what_a_build_reads_names_another_build():
    held = digest_record({"link": "shared", "not_in_built": ["locator"]})

    assert digest_record({"link": "static", "not_in_built": ["locator"]}) != held


def test_a_digest_is_as_long_as_every_other_name_golem_composes():
    assert len(digest_record({"link": "shared"})) == safe_part.DIGEST_LENGTH
