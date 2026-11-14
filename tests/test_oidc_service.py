from datetime import UTC, datetime, timedelta

import pytest

from scrobbler.extensions import db
from scrobbler.models import OidcLoginCode, User, UserIdentity
from scrobbler.oidc import service
from scrobbler.services.accounts import USERNAME_RE

ISSUER = "https://idp.test"


def claims(sub="sub-1", **extra):
    return {"iss": ISSUER, "sub": sub, **extra}


def count(model) -> int:
    return db.session.scalar(db.select(db.func.count()).select_from(model))


# --- Sign in ---------------------------------------------------------------------------


def test_first_sign_in_creates_a_passwordless_user(metric_delta):
    registrations = metric_delta("scrobbler_registrations_total")
    user = service.sign_in(
        claims(preferred_username="carol", email="carol@example.com"), auto_create=True
    )
    assert user.username == "carol" and user.email == "carol@example.com"
    assert user.password_hash is None and not user.has_password
    identity = service.find_identity(ISSUER, "sub-1")
    assert identity.user_id == user.id and identity.email == "carol@example.com"
    assert registrations.delta == 1


def test_repeat_sign_in_finds_the_same_user(metric_delta):
    first = service.sign_in(claims(preferred_username="carol"), auto_create=True)
    registrations = metric_delta("scrobbler_registrations_total")
    # Even if the provider now reports a different username, the subject decides who it is.
    again = service.sign_in(claims(preferred_username="renamed"), auto_create=True)
    assert again.id == first.id
    assert count(User) == 1 and count(UserIdentity) == 1
    assert registrations.delta == 0


def test_same_subject_from_another_issuer_is_a_different_account():
    first = service.sign_in(claims(preferred_username="carol"), auto_create=True)
    other = service.sign_in(
        {"iss": "https://other-idp.test", "sub": "sub-1", "preferred_username": "carol"},
        auto_create=True,
    )
    assert other.id != first.id and other.username == "carol2"


def test_username_collision_gets_a_numeric_suffix(make_user):
    make_user("carol")
    first = service.sign_in(claims("a", preferred_username="Carol"), auto_create=True)
    second = service.sign_in(claims("b", preferred_username="carol"), auto_create=True)
    assert (first.username, second.username) == ("Carol2", "carol3")


def test_never_links_to_an_existing_account_by_email(make_user):
    existing = make_user("alice", email="alice@example.com")
    user = service.sign_in(
        claims(preferred_username="alice", email="alice@example.com", email_verified=True),
        auto_create=True,
    )
    assert user.id != existing.id and user.username == "alice2"
    assert db.session.get(User, existing.id).password_hash is not None
    assert service.get_identity(existing) is None


def test_auto_create_off_refuses_new_users_but_not_known_ones():
    with pytest.raises(service.LoginError) as err:
        service.sign_in(claims(preferred_username="carol"), auto_create=False)
    assert err.value.reason == "provisioning_disabled"
    assert count(User) == 0
    user = service.sign_in(claims(preferred_username="carol"), auto_create=True)
    assert service.sign_in(claims(), auto_create=False).id == user.id


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"preferred_username": "dave.smith"}, "dave.smith"),
        ({"preferred_username": "Dave Smith!"}, "Dave_Smith_"),
        ({"preferred_username": "x" * 80}, "x" * 32),
        ({"preferred_username": "a"}, "user"),
        ({"email": "erin@example.com"}, "erin"),
        ({"preferred_username": "", "email": "frank@example.com"}, "frank"),
        ({}, "user"),
        ({"preferred_username": 42}, "user"),
        ({"preferred_username": "ünïcode"}, "_n_code"),
    ],
)
def test_username_derivation(extra, expected):
    user = service.sign_in(claims(**extra), auto_create=True)
    assert user.username == expected
    assert USERNAME_RE.match(user.username)


def test_suffixed_usernames_stay_within_32_characters(make_user):
    make_user("x" * 32)
    user = service.sign_in(claims(preferred_username="x" * 40), auto_create=True)
    assert len(user.username) == 32 and user.username.endswith("2")
    assert USERNAME_RE.match(user.username)


def test_missing_email_is_stored_empty():
    assert service.sign_in(claims(preferred_username="gus"), auto_create=True).email == ""


def test_overlong_email_is_truncated():
    long = "a" * 300 + "@example.com"
    user = service.sign_in(claims(preferred_username="hal", email=long), auto_create=True)
    assert len(user.email) == 255


# --- Link and unlink ---------------------------------------------------------------------


def test_link_an_existing_user(user):
    identity = service.link_identity(user, claims(email="alice@idp.test"))
    assert identity.user_id == user.id
    assert service.get_identity(user).subject == "sub-1"
    # ...and signing in with that identity now gives this user
    assert service.sign_in(claims(), auto_create=False).id == user.id
    assert user.password_hash is not None  # linking doesn't touch the password


def test_linking_the_same_identity_twice_is_a_no_op(user):
    first = service.link_identity(user, claims())
    assert service.link_identity(user, claims()).id == first.id
    assert count(UserIdentity) == 1


def test_identity_already_linked_to_another_user_is_refused(user, make_user):
    service.link_identity(make_user("bob"), claims())
    with pytest.raises(service.LinkError) as err:
        service.link_identity(user, claims())
    assert err.value.reason == "already_linked"
    assert service.get_identity(user) is None  # nothing moved


def test_a_user_with_an_identity_cant_link_a_second(user):
    service.link_identity(user, claims("first"))
    with pytest.raises(service.LinkError) as err:
        service.link_identity(user, claims("second"))
    assert err.value.reason == "already_connected"
    assert service.get_identity(user).subject == "first"


def test_unlink(user):
    service.link_identity(user, claims())
    assert service.unlink_identity(user) is True
    assert service.get_identity(user) is None
    assert service.unlink_identity(user) is False  # nothing left to remove


def test_unlink_needs_a_password(user):
    service.link_identity(user, claims())
    user.password_hash = None
    db.session.commit()
    with pytest.raises(service.LinkError) as err:
        service.unlink_identity(user)
    assert err.value.reason == "password_required"
    assert service.get_identity(user) is not None


def test_deleting_a_user_removes_their_identity(user):
    service.link_identity(user, claims())
    db.session.delete(user)
    db.session.commit()
    assert count(UserIdentity) == 0


# --- One-time login codes ----------------------------------------------------------------


def test_login_code_works_once(user):
    code = service.create_login_code(user)
    assert service.redeem_login_code(code).id == user.id
    assert service.redeem_login_code(code) is None


def test_login_code_is_stored_hashed(user):
    code = service.create_login_code(user)
    stored = db.session.scalar(db.select(OidcLoginCode.code_hash))
    assert stored != code and len(stored) == 64


def test_unknown_login_code(user):
    service.create_login_code(user)
    assert service.redeem_login_code("not-a-code") is None
    assert service.redeem_login_code("") is None


def test_expired_login_code(user):
    code = service.create_login_code(user)
    db.session.execute(
        db.update(OidcLoginCode).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    db.session.commit()
    assert service.redeem_login_code(code) is None


def test_expired_codes_are_cleaned_up_when_new_ones_are_made(user):
    service.create_login_code(user)
    db.session.execute(
        db.update(OidcLoginCode).values(expires_at=datetime.now(UTC) - timedelta(minutes=5))
    )
    db.session.commit()
    service.create_login_code(user)
    assert count(OidcLoginCode) == 1


def test_codes_are_independent(user, make_user):
    other = make_user("bob")
    a, b = service.create_login_code(user), service.create_login_code(other)
    assert service.redeem_login_code(b).id == other.id
    assert service.redeem_login_code(a).id == user.id
