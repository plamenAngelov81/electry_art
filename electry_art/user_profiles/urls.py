from django.urls import path, include

from electry_art.user_profiles.views import AccountRegisterView, AccountLogin, AccountLogOut, AccountDetailsView, \
    AccountEditView, ChangeAccPasswordView, PassChanged, PasswordResetDone, PasswordReset, \
    PasswordResetConfirm, PasswordResetComplete, SuperuserPanelView, AccountDeactivateView, AddressCreateView, \
    AddressUpdateView, AddressDeleteView, AccountRestoreView, AccountRestoreCompleteView, UserEmailSearchView, AccountDeleteView

urlpatterns = [
    path('', include([
        path('superuser-panel/', SuperuserPanelView.as_view(), name='superuser_panel'),
        path('register/', AccountRegisterView.as_view(), name='account_register'),
        path('login/', AccountLogin.as_view(), name='account_login'),
        path('logout/', AccountLogOut.as_view(), name='account_logout'),
        path('details/', AccountDetailsView.as_view(), name='account_details'),
        path('edit/', AccountEditView.as_view(), name='account_edit'),
        path('delete-account/', AccountDeleteView.as_view(), name='account_delete'),
        path('deactivate/', AccountDeactivateView.as_view(), name='account_deactivate'),
        path('users/search/', UserEmailSearchView.as_view(), name='user_email_search'),
        path('restore-account/<int:pk>/', AccountRestoreView.as_view(), name='account_restore'),
        path('restore-account/<int:pk>/complete/', AccountRestoreCompleteView.as_view(), name='account_restore_complete'),

        path('change-password/', ChangeAccPasswordView.as_view(), name='change_password'),
        path('pass-changed/', PassChanged.as_view(), name='password_change_done'),

        path('pass-reset/', PasswordReset.as_view(), name='reset_password'),
        path('pass-reset-send/', PasswordResetDone.as_view(), name='password_reset_done'),
        path('reset/<uidb64>/<token>/', PasswordResetConfirm.as_view(), name='password_reset_confirm'),
        path('pass-reset-complete/', PasswordResetComplete.as_view(), name='password_reset_complete'),

        path('addresses/add/', AddressCreateView.as_view(), name='address_add'),
        path('addresses/<int:pk>/edit/', AddressUpdateView.as_view(), name='address edit'),
        path('addresses/<int:pk>/delete/', AddressDeleteView.as_view(), name='address delete'),
    ])),
]