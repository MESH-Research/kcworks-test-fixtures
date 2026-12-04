# Part of KCWorks Test Fixtures
#
# Copyright (C) 2025-2026 MESH Research.
#
# KCWorks Test Fixtures is free software; you can redistribute it and/or modify
# it under the terms of the MIT License; see LICENSE file for more details.

"""User related pytest fixtures for testing."""

import datetime
from collections.abc import Callable
from typing import Any

import pytest
from flask import current_app
from flask_login import login_user
from flask_principal import AnonymousIdentity, Identity
from invenio_access.models import ActionRoles
from invenio_access.permissions import (
    any_user,
    authenticated_user,
    superuser_access,
)
from invenio_access.utils import get_identity
from invenio_accounts.models import User
from invenio_accounts.proxies import current_accounts
from invenio_accounts.testutils import login_user_via_session
from invenio_administration.permissions import administration_access_action
from invenio_oauth2server.models import Token
from invenio_oauth2server.proxies import current_oauth2server
from invenio_oauthclient.models import UserIdentity
from marshmallow import Schema, fields
from pytest_invenio.fixtures import UserFixtureBase
from requests_mock.adapter import _Matcher as Matcher


class CustomUserProfileSchema(Schema):
    """The default user profile schema for KCWorks tests."""

    full_name = fields.String()
    display_name = fields.String()
    affiliations = fields.String()
    name_parts = fields.String()
    name_parts_local = fields.String()
    identifier_email = fields.String()
    identifier_orcid = fields.String()
    identifier_kc_username = fields.String()
    identifier_other = fields.String()
    avatar_url = fields.String()
    unread_notifications = fields.String()


test_config_accounts: dict[str, Any] = {
    "ACCOUNTS_USER_PROFILE_SCHEMA": CustomUserProfileSchema(),
    "ACCOUNTS_DEFAULT_EMAIL_VISIBILITY": "public",
    "ACCOUNTS_DEFAULT_USER_VISIBILITY": "public",
}


def get_authenticated_identity(user: User | Identity) -> Identity:
    """Return an authenticated identity for the given user.

    If an Identity is provided, it is returned with the any_user and authenticated_user
    needs added.
    """
    identity = get_identity(user) if isinstance(user, User) else user
    identity.provides.add(any_user)
    identity.provides.add(authenticated_user)
    return identity


def get_durable_service_user(username: str) -> tuple[User, Identity]:
    """Return a session-seeded inter-app service account and its identity.

    Looks up accounts from package `SERVICE_ACCOUNTS` tuples (RUD + group
    collections), seeded by those packages' ensure hooks / `admin_roles`.

    Args:
        username: Service-account username (e.g. `svc-commons-profiles`,
            `svc-group-collections`).

    Returns:
        `(user, identity)` with roles loaded via `get_identity`.

    Raises:
        KeyError: If `username` is not a known service account.
        RuntimeError: If the account row is missing from the database.
    """
    from invenio_group_collections_kcworks.roles import (
        SERVICE_ACCOUNTS as GROUP_COLLECTIONS_SERVICE_ACCOUNTS,
    )

    from invenio_remote_user_data_kcworks.roles import (
        SERVICE_ACCOUNTS as REMOTE_USER_DATA_SERVICE_ACCOUNTS,
    )

    specs = REMOTE_USER_DATA_SERVICE_ACCOUNTS + GROUP_COLLECTIONS_SERVICE_ACCOUNTS
    try:
        spec = next(s for s in specs if s.username == username)
    except StopIteration as exc:
        raise KeyError(f"Unknown service account username: {username!r}") from exc

    user = current_accounts.datastore.find_user(username=spec.username)
    if user is None:
        user = current_accounts.datastore.find_user(email=spec.email)
    if user is None:
        raise RuntimeError(
            f"Expected durable service user {spec.username!r} ({spec.email!r}); "
            "ensure admin_roles / package ensure_service_capabilities ran"
        )
    return user, get_identity(user)


@pytest.fixture(scope="function")
def anon_identity():
    """Anonymous identity fixture for UI view tests.

    Returns:
        Identity: An anonymous identity with any_user need.
    """
    identity = AnonymousIdentity()
    identity.provides.add(any_user)
    return identity


@pytest.fixture(scope="function")
def mock_user_data_api(requests_mock, app) -> Callable:
    """Mock the user data api.

    This fixture is context-aware:
    - If IDMS_BASE_API_URL config exists, uses main project's complete implementation
    - Otherwise, returns a no-op function for contexts without IDMS (e.g.,
      stats-dashboard)

    The mocker mocks the three different sub/user related Profiles IDMS endpoints,
    providing the appropriate response shape from each.

    The wrapped function returns three requests_mock adapters allowing us to track
    calls to the mocked endpoints.

    Returns:
        Callable: Mock API call function.
    """
    # Check if IDMS config is available
    try:
        with app.app_context():
            base_url = current_app.config.get("IDMS_BASE_API_URL")
            has_idms = bool(base_url)
    except (RuntimeError, AttributeError):
        has_idms = False

    if has_idms:
        # Main project's complete implementation with two endpoints
        def mock_api_call(
            kc_username: str,
            oauth_id: str,
            mock_remote_data_subs: dict,
            mock_remote_data_members: dict,
            mock_remote_data_subs_username: dict,
        ) -> tuple[Matcher | None, Matcher | None]:
            base_url = current_app.config.get("IDMS_BASE_API_URL")

            mock_adapter_members = requests_mock.get(
                f"{base_url}members/{kc_username}",
                json=mock_remote_data_members,
            )
            mock_adapter_subs = requests_mock.get(
                f"{base_url}subs/?sub={oauth_id}",
                json=mock_remote_data_subs,
            )
            mock_adapter_subs_username = requests_mock.get(
                f"{base_url}subs/{kc_username}/",
                json=mock_remote_data_subs_username,
            )
            return mock_adapter_subs, mock_adapter_members, mock_adapter_subs_username

        return mock_api_call
    else:
        # No-op for contexts without IDMS (e.g., stats-dashboard)
        def mock_api_call(
            kc_username: str,
            oauth_id: str,
            mock_remote_data_subs: dict,
            mock_remote_data_members: dict,
        ) -> tuple[Matcher | None, Matcher | None]:
            """No-op mock for contexts without IDMS.

            Returns:
                tuple: None values for contexts without IDMS.
            """
            return None, None

        return mock_api_call


@pytest.fixture(scope="function")
def user_data_to_remote_data(requests_mock, app):
    """Factory fixture providing function to convert user data format.

    This fixture is context-aware:
    - If IDMS_BASE_API_URL config exists, returns main project's complete implementation
    - Otherwise, returns a no-op function for contexts without IDMS (e.g.,
      stats-dashboard)

    Returns:
        function: Function to convert user data to remote data format.
    """
    # Check if IDMS config is available
    try:
        with app.app_context():
            base_url = current_app.config.get("IDMS_BASE_API_URL")
            has_idms = bool(base_url)
    except (RuntimeError, AttributeError):
        has_idms = False

    if has_idms:
        # Main project's complete implementation with two formats
        def convert_user_data_to_remote_data(
            kc_username: str, email: str, user_data: dict, oauth_id: str = ""
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            """Convert user fixture data to format for remote data.

            Returns:
                tuple[dict, dict, dict]: Returns three dictionaries with
                    the same user data:
                    [0] in the shape returned from the "subs" endpoint
                      using the "sub" parameter,
                    [1] in the shape returned from the "members" endpoint,
                    [2] in the shape returned from the "subs" endpoint
                      using the username as a path argument.
            """
            if hasattr(user_data, "data"):
                profile_data = user_data["data"][0].get("profile", {})
            else:
                profile_data = user_data

            mock_profile = {
                "username": kc_username,
                "email": email,
                "name": profile_data.get("name", ""),
                "first_name": profile_data.get("first_name", ""),
                "last_name": profile_data.get("last_name", ""),
                "institutional_affiliation": profile_data.get(
                    "institutional_affiliation", ""
                ),
                "orcid": profile_data.get("orcid", ""),
                "groups": profile_data.get("groups", ""),
                "memberships": profile_data.get("memberships", []),
                "is_superadmin": profile_data.get("is_superadmin", False),
            }

            mock_remote_data = {
                "data": [
                    {
                        "sub": oauth_id if oauth_id else profile_data.get("oauth_id"),
                        "profile": mock_profile,
                        "idp_name": "Michigan State University",
                    },
                ],
                "next": None,
                "previous": None,
                "meta": {"authorized": True},
            }

            # NOTE: Currently we don't try to mock a user who has multiple idps
            # (and so multiple subs) configured with cilogon, so we don't have
            # multiple "data" list items at the subs/<username>/ endpoint. This
            # makes the two subs endpoints identical. We may change this later.
            return mock_remote_data, mock_profile, mock_remote_data

        return convert_user_data_to_remote_data
    else:
        # No-op for contexts without IDMS (e.g., stats-dashboard)
        def convert_user_data_to_remote_data(
            kc_username: str, email: str, user_data: dict, oauth_id: str = ""
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            """No-op converter for contexts without IDMS.

            Returns:
                tuple[dict, dict]: Empty dictionaries for contexts without IDMS.
            """
            return {}, {}

        return convert_user_data_to_remote_data


class AugmentedUserFixture(UserFixtureBase):
    """Augmented UserFixtureBase class."""

    def __init__(self, *args, **kwargs):
        """Initialize the AugmentedUserFixture."""
        super().__init__(*args, **kwargs)
        self.mock_adapter_members: Matcher | None = None
        self.mock_adapter_subs: Matcher | None = None
        self.allowed_token: str | None = None


@pytest.fixture(scope="function")
def user_factory(
    app,
    db,
    requests_mock,
    mock_user_data_api,
    user_data_to_remote_data,
) -> Callable:
    """Factory for creating test users.

    Returns:
        a factory function that returns a user.
    """

    def make_user(
        email: str = "myuser@inveniosoftware.org",
        password: str = "password",
        token: bool = False,
        admin: bool = False,
        oauth_src: str | None = "cilogon",
        oauth_id: str | None = "1234",
        orcid: str | None = "",
        kc_username: str | None = "myuser",
        new_remote_data: dict | None = None,
        scopes: list[str] | None = None,
    ) -> AugmentedUserFixture:
        """Create an augmented pytest-invenio user fixture.

        Parameters:
            email: The email address of the user.
            password: The password of the user.
            token: Whether the user should have a token.
            admin: Whether the user should have admin access.
            oauth_src: The source of the user's oauth authentication.
            oauth_id: The user's ID for oauth authentication.
            kc_username: The user's username on Knowledge Commons.
            new_remote_data: The user's remote data for mocking api responses.
            scopes: OAuth scope ids for the personal token. When `token` is
                True and this is omitted, all registered scopes (including
                internal) are granted so suite tests exercise permission
                policy rather than accidental empty scopes.

        Returns:
            The created UserFixture object. This has the following attributes:
            - user: The created Invenio User object.
            - mock_adapter: The requests_mock adapter for the api call to
                sync user data from the remote service.
            - identity: The identity of the user.
            - allowed_token: The API auth token of the user.
        """
        new_remote_data = new_remote_data or {}

        # Check if IDMS config is available to determine which format to use
        try:
            with app.app_context():
                base_url = current_app.config.get("IDMS_BASE_API_URL")
                has_idms = bool(base_url)
        except (RuntimeError, AttributeError):
            has_idms = False

        # Mock remote data that's already in the user fixture (only if IDMS available)
        if has_idms:
            # Main project's complete implementation with two endpoints
            mock_data_subs, mock_data_members, mock_data_subs_username = (
                user_data_to_remote_data(
                    new_remote_data.get("kc_username") or kc_username or oauth_id or "",
                    new_remote_data.get("email") or email,
                    new_remote_data,
                    oauth_id,
                )
            )
            # Mock the remote api call.
            mock_adapter_subs, mock_adapter_members, mock_adapter_subs_username = (
                mock_user_data_api(
                    new_remote_data.get("kc_username") or kc_username or oauth_id or "",
                    oauth_id or "",
                    mock_data_subs,
                    mock_data_members,
                    mock_data_subs_username,
                )
            )
        else:
            # No-op for contexts without IDMS (e.g., stats-dashboard)
            mock_adapter_subs = None
            mock_adapter_members = None
            mock_adapter_subs_username = None

        u = AugmentedUserFixture(
            email=email,
            password=password,  # already hashed downstream
        )
        u.create(app, db)
        u.user.verified_at = datetime.datetime.now(datetime.UTC)

        if token:
            token_scopes = scopes
            if token_scopes is None:
                token_scopes = [
                    sid
                    for sid, _ in current_oauth2server.scope_choices(
                        exclude_internal=False
                    )
                ]
            u.allowed_token = Token.create_personal(
                "webhook",
                u.id,
                scopes=token_scopes,
            ).access_token

        if admin:
            # Use find_or_create_role: passing the string "administration" to
            # add_role_to_user resolves via find_role only; if the role row is
            # missing in this session, _prepare_role_modify_args returns None and
            # user.roles.append(None) raises FlushError on flush.
            datastore = app.extensions["security"].datastore
            role = datastore.find_or_create_role(name="administration")
            datastore.add_role_to_user(u.user, role)

        if u.user and orcid:
            profile = u.user.user_profile
            profile["identifier_orcid"] = orcid
            u.user.user_profile = profile

        if u.user and kc_username:
            profile = u.user.user_profile
            profile["identifier_kc_username"] = kc_username
            u.user.user_profile = profile

        if u.user and oauth_src and oauth_id:
            if has_idms:
                # Main project's complete OAuth setup
                u.user.username = kc_username
                u.mock_adapter_members = mock_adapter_members
                u.mock_adapter_subs = mock_adapter_subs
                u.mock_adapter_subs_username = mock_adapter_subs_username
                UserIdentity.create(u.user, oauth_src, oauth_id)
            else:
                # Minimal setup for contexts without IDMS (e.g., stats-dashboard)
                u.user.username = f"test-{email.split('@')[0]}"
                # OAuth-related attributes remain None (no-op)

        u.user.mock = True

        current_accounts.datastore.commit()

        return u

    return make_user


@pytest.fixture(scope="function")
def service_user_factory(user_factory) -> Callable[..., AugmentedUserFixture]:
    """Factory for non-admin users without OAuth identity (capability roles).

    Forwards `token` / `scopes` to `user_factory`. When `token` is True and
    `scopes` is omitted, the personal token receives all registered scopes
    (same default as `user_factory`).

    Returns:
        A callable `(*, email, token=False, scopes=None) -> AugmentedUserFixture`
        suitable for assigning service-capability roles via `assign_roles`.
    """

    def make_service_user(
        *,
        email: str,
        token: bool = False,
        scopes: list[str] | None = None,
    ) -> AugmentedUserFixture:
        return user_factory(
            email=email,
            admin=False,
            token=token,
            scopes=scopes,
            oauth_src=None,
            oauth_id=None,
            kc_username=None,
        )

    return make_service_user


@pytest.fixture(scope="function")
def admin_role_need(app, db):
    """Store 1 role with 'superuser-access' ActionNeed.

    WHY: This is needed because expansion of ActionNeed is
         done on the basis of a User/Role being associated with that Need.
         If no User/Role is associated with that Need (in the DB), the
         permission is expanded to an empty list.

    Returns:
        Role: The created admin role.
    """
    role = current_accounts.datastore.find_or_create_role(name="administration")
    current_accounts.datastore.commit()

    for existing in ActionRoles.query_by_action(administration_access_action).all():
        if existing.role_id == role.id:
            return existing.need

    action_role = ActionRoles.create(action=administration_access_action, role=role)
    db.session.add(action_role)

    db.session.commit()
    return action_role.need


@pytest.fixture(scope="function")
def admin(user_factory) -> AugmentedUserFixture:
    """Admin user for requests.

    Returns:
        AugmentedUserFixture: Admin user fixture.
    """
    u: AugmentedUserFixture = user_factory(
        email="admin@inveniosoftware.org",
        password="password",
        admin=True,
        token=True,
        oauth_src=None,
        oauth_id=None,
        kc_username=None,
    )

    return u


@pytest.fixture(scope="function")
def superuser_role_need(db):
    """Store 1 role with 'superuser-access' ActionNeed.

    WHY: This is needed because expansion of ActionNeed is
         done on the basis of a User/Role being associated with that Need.
         If no User/Role is associated with that Need (in the DB), the
         permission is expanded to an empty list.

    Returns:
        Role: The created superuser role.
    """
    role = current_accounts.datastore.find_or_create_role(name="superuser-access")
    current_accounts.datastore.commit()

    for existing in ActionRoles.query_by_action(superuser_access).all():
        if existing.role_id == role.id:
            return existing.need

    action_role = ActionRoles.create(action=superuser_access, role=role)
    db.session.add(action_role)

    db.session.commit()

    return action_role.need


@pytest.fixture(scope="function")
def superuser_identity(
    admin: AugmentedUserFixture, superuser_role_need, db
) -> Identity:
    """Superuser identity fixture.

    Returns:
        Identity: Superuser identity.
    """
    # Merge the user to ensure it's attached to the current session
    merged_user = db.session.merge(admin.user)
    identity = get_identity(merged_user)
    identity.provides.add(superuser_role_need)
    return identity


@pytest.fixture(scope="module")
def user1_data() -> dict:
    """Data for user1.

    Returns:
        dict: User data dictionary.
    """
    return {
        "data": [
            {
                "sub": "user1",
                "profile": {
                    "oauth_id": "1",
                    "username": "user1",
                    "email": "user1@inveniosoftware.org",
                    "name": "User Number One",
                    "first_name": "User Number",
                    "last_name": "One",
                    "institutional_affiliation": "Michigan State University",
                    "orcid": "0000-0002-1825-0097",  # official dummy orcid
                    "preferred_language": "en",
                    "time_zone": "UTC",
                    "groups": [
                        {"id": 12345, "name": "awesome-mock", "role": "administrator"},
                        {"id": 67891, "name": "admin", "role": "member"},
                    ],
                },
            }
        ],
        "next": None,
        "previous": None,
        "meta": {"authorized": True},
    }


user_data_set = {
    "joanjett": {
        "oauth_id": "joanjett1",
        "kc_username": "joanjett",
        "email": "jj@inveniosoftware.com",
        "name": "Joan Jett",
        "first_name": "Joan",
        "last_name": "Jett",
        "institutional_affiliation": "Uc Davis",
        "orcid": "",
        "groups": [],
    },
    "user1": {
        "oauth_id": "id1",
        "kc_username": "user1",
        "email": "user1@inveniosoftware.org",
        "name": "User Number One",
        "first_name": "User Number",
        "last_name": "One",
        "institutional_affiliation": "Michigan State University",
        "orcid": "0000-0002-1825-0097",  # official dummy orcid
        "preferred_language": "en",
        "time_zone": "UTC",
        "groups": [
            {"id": 12345, "name": "awesome-mock", "role": "administrator"},
            {"id": 67891, "name": "admin", "role": "member"},
        ],
    },
    "user2": {
        "oauth_id": "doe2",
        "kc_username": "janedoe",
        "email": "jane.doe@msu.edu",
        "name": "Jane Doe",
        "first_name": "Jane",
        "last_name": "Doe",
        "institutional_affiliation": "College Of Human Medicine",
        "orcid": "0000-0002-1825-0097",  # official dummy orcid
    },
    "user3": {
        "oauth_id": "gihctester3",
        "kc_username": "gihctester",
        "email": "ghosthc@email.ghostinspector.com",
        # FIXME: Unobfuscated email not sent by
        # KC because no email marked as official.
        # Also, different email address than shown in KC profile.
        "name": "Ghost Hc",
        "first_name": "Ghost",
        "last_name": "Hc",
        "groups": [
            {"id": 1004089, "name": "Teaching and Learning", "role": "member"},
            {
                "id": 1004090,
                "name": "Humanities, Arts, and Media",
                "role": "member",
            },
            {
                "id": 1004091,
                "name": "Technology, Networks, and Sciences",
                "role": "member",
            },
            {
                "id": 1004092,
                "name": "Social and Political Issues",
                "role": "member",
            },
            {
                "id": 1004093,
                "name": "Educational and Cultural Institutions",
                "role": "member",
            },
            {
                "id": 1004094,
                "name": "Publishing and Archives",
                "role": "member",
            },
            {
                "id": 1004651,
                "name": "Hidden Testing Group New Name",
                "role": "administrator",
            },
            {
                "id": 1004939,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004940,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004941,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004942,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004943,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004944,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004945,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004946,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004947,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004948,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004949,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004950,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004951,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004952,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
            {
                "id": 1004953,
                "name": "GI Hidden Group for testing",
                "role": "administrator",
            },
        ],
    },
    "user4": {
        "oauth_id": "ghostrjtester4",
        "kc_username": "ghostrjtester",
        "email": "jrghosttester@email.ghostinspector.com",
        "name": "Ghost Tester",
        "first_name": "Ghost",
        "last_name": "Tester",
        "institutional_affiliation": "Michigan State University",
        "orcid": "0000-0002-1825-0097",  # official dummy orcid
        "groups": [],
    },
}


@pytest.fixture(scope="function")
def client_with_login(requests_mock, app):
    """Log in a user to the client.

    Returns a factory function that returns a client with a logged in user.

    Returns:
        function: Function to log in a user to a client.
    """

    def log_in_user(
        client,
        user: User,
    ):
        """Log in a user to the client.

        Parameters:
            client: The client to log in with.
            user: The user to log in.

        Returns:
            FlaskClient: The client with the user logged in.
        """
        login_user(user)
        login_user_via_session(client, email=user.email)
        return client

    return log_in_user
