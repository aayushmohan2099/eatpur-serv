from django.urls import path
from .views import *

urlpatterns = [
    # 1, 2 & 3) User endpoints
    path('users/', UserListAPIView.as_view(), name='user-list'),
    path('users/excel-imported/', ExcelImportedCustomerListAPIView.as_view(), name='excel-imported-customer-list'),
    path('users/create/', UserCreateAPIView.as_view(), name='user-create'),
    path('users/upload-excel/', CustomerExcelUploadAPIView.as_view(), name='customer-excel-upload'),
    path('users/detail/<int:user_id>/', UserDetailAPIView.as_view(), name='user-detail'),
    path('users/update-delete/<int:user_id>/', UserUpdateDestroyAPIView.as_view(), name='user-update-delete'),

    # 4 & 5) Role endpoints
    path('roles/', RoleListAPIView.as_view(), name='role-list'),
    path('roles/create/', RoleCreateAPIView.as_view(), name='role-create'),
    path('roles/<int:pk>/', RoleRetrieveUpdateDestroyAPIView.as_view(), name='role-detail-update-delete'),

    # Address endpoints
    path('api/address/', AddressListCreateAPIView.as_view(), name='address_list_create'),
    path('api/address/<int:address_id>/', AddressRetrieveUpdateDestroyAPIView.as_view(), name='address_detail_update_delete'),
]