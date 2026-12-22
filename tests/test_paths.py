import pytest

from apiharvest.infer.paths import PathTemplater
from apiharvest.patterns import Known, data_keys, id_kind, known_values


def templates(paths: list[str], **kwargs: object) -> dict[str, str]:
    templater = PathTemplater(paths, **kwargs)  # type: ignore[arg-type]
    result: dict[str, str] = {}
    for path in paths:
        resolved = templater.resolve(path)
        assert resolved is not None, path
        result[path] = resolved.template
    return result


@pytest.mark.parametrize(
    ("segment", "kind"),
    [
        ("42", "integer"),
        ("3f2b8c1e-9d4a-4c5e-8f6a-1b2c3d4e5f60", "uuid"),
        ("507f1f77bcf86cd799439011", "hex"),
        ("cus_N1x8a2BcQ", "prefixed"),
        ("2026-12-22", "date"),
        ("aB3dE5fG7hJ9kL1mN", "token"),
        ("users", None),
        ("v1", None),
        ("deadbeefcafe", None),  # hex-looking word without digits
        ("user_profiles", None),
    ],
)
def test_id_kind(segment: str, kind: str | None) -> None:
    assert id_kind(segment) == kind


def test_integer_ids_become_named_params() -> None:
    result = templates(["/users/1", "/users/2", "/users/2/posts", "/users"])
    assert result["/users/1"] == "/users/{user_id}"
    assert result["/users/2/posts"] == "/users/{user_id}/posts"
    assert result["/users"] == "/users"


def test_single_observation_is_enough_for_ids() -> None:
    assert templates(["/orders/3f2b8c1e-9d4a-4c5e-8f6a-1b2c3d4e5f60"]) == {
        "/orders/3f2b8c1e-9d4a-4c5e-8f6a-1b2c3d4e5f60": "/orders/{order_id}"
    }


def test_static_word_survives_next_to_ids() -> None:
    result = templates(["/users/me", "/users/7", "/users/8"])
    assert result["/users/me"] == "/users/me"
    assert result["/users/7"] == "/users/{user_id}"


def test_nested_params_get_distinct_names() -> None:
    result = templates(["/categories/3/items/9", "/categories/4/items/10"])
    assert result["/categories/3/items/9"] == "/categories/{category_id}/items/{item_id}"


def test_consecutive_params_are_deduplicated() -> None:
    result = templates(["/files/12/34"])
    assert result["/files/12/34"] == "/files/{file_id}/{id}"


def test_version_prefix_is_not_used_as_name() -> None:
    assert templates(["/api/v2/42"])["/api/v2/42"] == "/api/v2/{id}"


def test_merged_subtrees_are_collapsed_again() -> None:
    result = templates(["/a/1/b/5", "/a/2/b/6", "/a/3/c"])
    assert result["/a/1/b/5"] == "/a/{a_id}/b/{b_id}"
    assert result["/a/3/c"] == "/a/{a_id}/c"


def test_many_same_shape_words_become_a_param() -> None:
    owners = ["torvalds", "gvanrossum", "antirez", "dhh", "tj", "sindresorhus", "yyx", "mitsuhiko"]
    result = templates([f"/repos/{o}/settings" for o in owners])
    assert set(result.values()) == {"/repos/{repo}/settings"}


def test_few_words_stay_static() -> None:
    result = templates(["/posts", "/users", "/todos"])
    assert result == {"/posts": "/posts", "/users": "/users", "/todos": "/todos"}


def test_words_with_different_shapes_stay_static() -> None:
    paths = [f"/r{i}" for i in range(8)] + ["/r0/x"]
    assert templates(paths, threshold=8)["/r1"] == "/r1"


def test_threshold_zero_disables_word_folding() -> None:
    owners = [f"name{chr(97 + i)}x" for i in range(10)]
    result = templates([f"/u/{o}" for o in owners], threshold=0)
    assert result["/u/nameax"] == "/u/nameax"


def test_explicit_templates_win() -> None:
    templater = PathTemplater(
        ["/repos/torvalds/linux", "/repos/rust-lang/rust"],
        templates=["/repos/{owner}/{repo}"],
    )
    resolved = templater.resolve("/repos/torvalds/linux")
    assert resolved is not None
    assert resolved.template == "/repos/{owner}/{repo}"
    assert resolved.params == (("owner", "torvalds"), ("repo", "linux"))


def test_trailing_slash_and_double_slash_are_normalized() -> None:
    result = templates(["/users/5/", "/users//6"])
    assert set(result.values()) == {"/users/{user_id}"}


def test_root_path() -> None:
    assert templates(["/"]) == {"/": "/"}


def test_unknown_path_does_not_resolve() -> None:
    assert PathTemplater(["/a"]).resolve("/b") is None


@pytest.mark.parametrize("bad", ["/a/{x}/{x}", "/a/{x-y}", "/a/pre{x}"])
def test_invalid_templates_are_rejected(bad: str) -> None:
    with pytest.raises(ValueError, match="template"):
        PathTemplater([], templates=[bad])


@pytest.mark.parametrize(
    ("segment", "kind"),
    [
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOjF9.c2lnbmF0dXJl", "jwt"),
        ("john.doe@example.com", "email"),
        ("aBcDeFgHiJkLmNoPqR", "token"),  # random-case letters
        ("dGhpcyBpcyBhIHNlY3JldA0K+/=", "token"),  # base64
        ("getUserProfileSettings", None),  # camelCase word
    ],
)
def test_captured_values_are_identifiers(segment: str, kind: str) -> None:
    assert id_kind(segment) == kind


def test_secrets_and_emails_in_paths_are_templated() -> None:
    result = templates(
        [
            "/auth/confirm/eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOjF9.c2lnbmF0dXJl",
            "/users/john.doe@example.com",
        ]
    )
    assert result["/users/john.doe@example.com"] == "/users/{user_id}"
    assert "eyJ" not in result["/auth/confirm/eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOjF9.c2lnbmF0dXJl"]


def test_owner_repo_paths_fold_without_shared_child_names() -> None:
    pairs = [
        ("torvalds", "linux"), ("gvanrossum", "cpython"), ("antirez", "redis"), ("dhh", "rails"),
        ("tj", "commander"), ("sindresorhus", "got"), ("yyx", "vue"), ("mitsuhiko", "flask"),
    ]  # fmt: skip
    result = templates([f"/repos/{o}/{r}" for o, r in pairs])
    assert set(result.values()) == {"/repos/{repo}/{param}"}


def test_one_outlier_does_not_block_folding() -> None:
    owners = [f"user{chr(97 + i)}x" for i in range(9)]
    paths = [f"/u/{o}/profile" for o in owners] + ["/u/settings"]
    result = templates(paths)
    assert result["/u/userax/profile"] == "/u/{u}/profile"
    assert result["/u/settings"] == "/u/settings"


def test_collection_names_never_fold() -> None:
    names = ["posts", "users", "todos", "albums", "photos", "comments", "tags", "teams", "files"]
    result = templates([f"/{n}/1" for n in names])
    assert result["/posts/1"] == "/posts/{post_id}"
    assert result["/teams/1"] == "/teams/{team_id}"


def test_leading_small_number_is_a_version() -> None:
    result = templates(["/1/indexes/items/query", "/1/isalive"])
    assert result["/1/isalive"] == "/1/isalive"
    assert result["/1/indexes/items/query"] == "/1/indexes/items/query"


def test_leading_number_alone_is_still_an_id() -> None:
    assert templates(["/42"])["/42"] == "/{id}"


def test_raw_braces_in_captured_paths_are_escaped() -> None:
    result = templates(["/files/{item-id}"])
    assert result["/files/{item-id}"] == "/files/%7Bitem-id%7D"


def test_explicit_templates_most_specific_first() -> None:
    templater = PathTemplater([], templates=["/users/{id}", "/users/me"])
    me = templater.resolve("/users/me")
    other = templater.resolve("/users/5")
    assert me is not None and me.template == "/users/me"
    assert other is not None and other.template == "/users/{id}"


def test_words_with_different_responses_stay_apart() -> None:
    names = ["me", "cards", "inventory", "shop", "friends", "stats", "season", "wallet", "quests"]
    pairs = [(f"/api/{n}", ("object", frozenset({f"{n}_a", f"{n}_b"}))) for n in names]
    templater = PathTemplater(pairs)
    assert {templater.resolve(f"/api/{n}").template for n in names} == {f"/api/{n}" for n in names}  # type: ignore[union-attr]


def test_words_with_similar_responses_fold() -> None:
    slugs = ["linux", "redis", "rails", "flask", "vue", "got", "react", "django", "numpy"]
    pairs = [(f"/sets/{s}", ("object", frozenset({"id", "name", "cards"}))) for s in slugs]
    templater = PathTemplater(pairs)
    assert templater.resolve("/sets/linux").template == "/sets/{set}"  # type: ignore[union-attr]


def test_id_keyed_map_responses_count_as_similar() -> None:
    files = [f"/media/p/{n:04d}/{m}.json" for n, m in zip(range(9), "abcdefghi", strict=True)]
    templater = PathTemplater([(f, ("map", frozenset())) for f in files])
    assert len({templater.resolve(f).template for f in files}) == 1  # type: ignore[union-attr]


def test_prefix_template_names_leading_values_and_templates_the_rest() -> None:
    paths = [
        "/acme/shop/pull/10/page_data/merge_box",
        "/acme/shop/_sidebar",
        "/acme/shop/issues/7/edit_form",
        "/notifications/indicator",
    ]
    result = templates(paths, templates=["/{owner}/{repo}/**"])
    assert result == {
        "/acme/shop/pull/10/page_data/merge_box": "/{owner}/{repo}/pull/{pull_id}/page_data/merge_box",
        "/acme/shop/_sidebar": "/{owner}/{repo}/_sidebar",
        "/acme/shop/issues/7/edit_form": "/{owner}/{repo}/issues/{issue_id}/edit_form",
        "/notifications/indicator": "/notifications/indicator",
    }
    resolved = PathTemplater(paths, templates=["/{owner}/{repo}/**"]).resolve("/x/y/_sidebar")
    assert resolved is not None
    assert resolved.params == (("owner", "x"), ("repo", "y"))


def test_prefix_template_skips_words_seen_as_literals() -> None:
    paths = ["/messaging/banner", "/messaging/nudges/pull_request", "/acme/shop/_sidebar"]
    result = templates(paths, templates=["/{owner}/{repo}/**"])
    assert result["/messaging/nudges/pull_request"] == "/messaging/nudges/pull_request"
    assert result["/acme/shop/_sidebar"] == "/{owner}/{repo}/_sidebar"


def test_prefix_template_needs_a_following_segment() -> None:
    result = templates(["/acme/shop", "/acme/shop/x"], templates=["/{owner}/{repo}/**"])
    assert result["/acme/shop"] == "/acme/shop"


@pytest.mark.parametrize("bad", ["/**", "/a/**/b", "/a/b*"])
def test_bad_prefix_templates(bad: str) -> None:
    with pytest.raises(ValueError, match="template"):
        PathTemplater([], templates=[bad])


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["id", "name"], set()),
        (["1042", "name"], {"1042"}),
        (["assets/img", "a b"], {"assets/img", "a b"}),
        (["item-1000000000001"], {"item-1000000000001"}),
        (["packs:promo-22", "og:title"], {"packs:promo-22"}),
        ([f"slot_{i}" for i in range(4)], {f"slot_{i}" for i in range(4)}),
        (["line1", "line2", "line3"], set()),
    ],
)
def test_data_keys(keys: list[str], expected: set[str]) -> None:
    assert data_keys(keys) == expected


@pytest.mark.parametrize("field", ["id", "report_id", "reportId", "uuid"])
def test_a_short_id_the_traffic_names_becomes_a_parameter(field: str) -> None:
    known = known_values([{"data": [{field: "rep_81"}]}])
    templater = PathTemplater(["/api/reports", "/api/reports/rep_81"], known=known)
    resolved = templater.resolve("/api/reports/rep_81")
    assert resolved is not None and resolved.template == "/api/reports/{report_id}"


def test_slugs_and_user_names_follow_a_collection_only() -> None:
    known = known_values([{"items": [{"slug": "blue-shirt"}, {"login": "search"}]}])
    templater = PathTemplater(
        ["/api/products/blue-shirt", "/api/search", "/api/settings/top_10"], known=known
    )
    products = templater.resolve("/api/products/blue-shirt")
    assert products is not None and products.template == "/api/products/{product}"
    for path in ("/api/search", "/api/settings/top_10"):  # routes, not values
        resolved = templater.resolve(path)
        assert resolved is not None and resolved.template == path


def test_words_stay_words_without_a_digit_or_in_other_fields() -> None:
    documents = [{"id": "settings"}, {"title": "step_2"}, {"id": "v2"}]
    assert known_values(documents) == Known()
