from django.urls import path

from . import views

urlpatterns = [
    # Auth / API tokens
    path("api/v1/auth/tokens", views.APITokenListView.as_view(), name="api-token-list"),
    path(
        "api/v1/auth/tokens/<uuid:uuid>",
        views.APITokenDetailView.as_view(),
        name="api-token-detail",
    ),
    # Users
    path("api/v1/users", views.UserListView.as_view(), name="user-list"),
    path("api/v1/users/me", views.UserMeView.as_view(), name="user-me"),
    path(
        "api/v1/users/me/password",
        views.PasswordView.as_view(),
        name="user-password",
    ),
    path("api/v1/users/me/avatar", views.UserAvatarView.as_view(), name="user-avatar"),
    path(
        "api/v1/users/me/groups",
        views.MembershipListView.as_view(),
        name="user-memberships",
    ),
    path(
        "api/v1/users/presence", views.UserPresenceView.as_view(), name="user-presence"
    ),
    path(
        "api/v1/users/password-rules",
        views.PasswordRulesView.as_view(),
        name="user-password-rules",
    ),
    path(
        "api/v1/users/<int:user_id>",
        views.UserDetailView.as_view(),
        name="user-detail",
    ),
    path(
        "api/v1/users/<int:user_id>/avatar",
        views.UserAvatarRetrieveView.as_view(),
        name="user-avatar-retrieve",
    ),
    path("api/v1/groups", views.GroupListView.as_view(), name="group-list"),
    # Settings
    path("api/v1/settings", views.SettingsListView.as_view(), name="settings-list"),
    path(
        "api/v1/settings/<str:module>",
        views.SettingsModuleView.as_view(),
        name="settings-module",
    ),
    path(
        "api/v1/settings/<str:module>/<str:key>",
        views.SettingDetailView.as_view(),
        name="setting-detail",
    ),
]
