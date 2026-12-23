import openpyxl
from django.contrib.auth.hashers import make_password
from django.shortcuts import render
from rest_framework import generics, permissions, status
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import *
from .serializers import *
from .pagination import StandardResultsSetPagination
from .permissions import IsRoleIdFive


def get_client_ip(request):
    """Utility function to extract client IP from the request."""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0]
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip


# ===========================================================================
# 1, 2 & 3) USER APIS
# ===========================================================================

class UserListAPIView(generics.ListAPIView):
    """
    1) Paginated user listing (15 items per page).
    """
    queryset = CustomUser.objects.filter(is_deleted=False)
    serializer_class = UserDetailSerializer
    pagination_class = StandardResultsSetPagination
    permission_classes = [permissions.IsAuthenticated]


class ExcelImportedCustomerListAPIView(generics.ListAPIView):
    """Paginated customer list for the Excel-imported customers tab."""
    queryset = CustomUser.objects.filter(is_deleted=False, is_excel_imported=True)
    serializer_class = UserDetailSerializer
    pagination_class = StandardResultsSetPagination
    permission_classes = [permissions.IsAuthenticated]


class UserDetailAPIView(generics.RetrieveAPIView):
    """
    1) Returns ALL related fields of a user with role details.
    """
    queryset = CustomUser.objects.filter(is_deleted=False)
    serializer_class = UserDetailSerializer
    permission_classes = [permissions.IsAuthenticated]

    lookup_field = 'id'
    lookup_url_kwarg = 'user_id'


class UserCreateAPIView(generics.CreateAPIView):
    """
    2) User creation API.
    """
    queryset = CustomUser.objects.all()
    serializer_class = UserCreateUpdateSerializer
    permission_classes = [permissions.IsAuthenticated]


class UserUpdateDestroyAPIView(generics.RetrieveUpdateDestroyAPIView):
    """
    3) User updation and deletion API.
    """
    queryset = CustomUser.objects.filter(is_deleted=False)
    serializer_class = UserCreateUpdateSerializer
    permission_classes = [permissions.IsAuthenticated]

    lookup_field = 'id'
    lookup_url_kwarg = 'user_id'

    def perform_destroy(self, instance):
        """
        Triggers the custom soft_delete method on the CustomUser model.
        """
        ip = get_client_ip(self.request)
        instance.soft_delete(ip=ip)


# ===========================================================================
# BULK CUSTOMER EXCEL UPLOAD API
# ===========================================================================

class CustomerExcelUploadAPIView(APIView):
    """
    POST: Excel (.xlsx) file se bulk customers upload karne ke liye.
    Expected columns: name, email, phone (order kuch bhi ho sakta hai)
    """
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, *args, **kwargs):
        serializer = CustomerExcelUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        excel_file = serializer.validated_data['file']
        client_ip = get_client_ip(request)

        try:
            workbook = openpyxl.load_workbook(excel_file)
            sheet = workbook.active
        except Exception:
            return Response(
                {"status": False, "message": "Invalid ya corrupted Excel file."},
                status=status.HTTP_400_BAD_REQUEST
            )

        headers = [
            str(cell.value).strip().lower() if cell.value else ""
            for cell in sheet[1]
        ]

        col_map = {}
        for idx, header in enumerate(headers):
            if header in ("name", "username", "customer_name"):
                col_map["username"] = idx
            elif header in ("email", "email_id"):
                col_map["email"] = idx
            elif header in ("phone", "mobile", "phone_number", "mobile_number"):
                col_map["mobile"] = idx

        if "username" not in col_map or "mobile" not in col_map:
            return Response(
                {
                    "status": False,
                    "message": "Excel file contains invalid columns does not have the required columns like 'username' and 'mobile'or'Email'."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        customer_role, _ = Role.objects.get_or_create(role_name="CUSTOMER")

        created_users = []
        errors = []

        existing_usernames = set(CustomUser.all_objects.values_list("username", flat=True))
        existing_mobiles = set(CustomUser.all_objects.values_list("mobile", flat=True))
        existing_emails = set(
            CustomUser.all_objects.exclude(email__isnull=True).values_list("email", flat=True)
        )

        for row_num, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
            if not any(row):
                continue

            raw_username = row[col_map["username"]]
            raw_mobile = row[col_map["mobile"]]
            raw_email = row[col_map["email"]] if "email" in col_map else None

            username = str(raw_username).strip() if raw_username else ""
            mobile = str(raw_mobile).strip().split(".")[0] if raw_mobile else ""
            email = str(raw_email).strip().lower() if raw_email else None
            if email == "":
                email = None

            if not username or not mobile:
                errors.append(f"Row {row_num}: Name or mobile number is missing.")
                continue

            if username in existing_usernames:
                errors.append(f"Row {row_num}: Username '{username}' already exists.")
                continue

            if mobile in existing_mobiles:
                errors.append(f"Row {row_num}: Mobile '{mobile}' already exists.")
                continue

            if email and email in existing_emails:
                errors.append(f"Row {row_num}: Email '{email}' already exists.")
                continue

            user_obj = CustomUser(
                username=username,
                mobile=mobile,
                email=email,
                role=customer_role,
                password=make_password(mobile),
                created_by_ip=client_ip,
                is_active=True,
                is_excel_imported=True,
            )
            created_users.append(user_obj)

            existing_usernames.add(username)
            existing_mobiles.add(mobile)
            if email:
                existing_emails.add(email)

        if created_users:
            CustomUser.objects.bulk_create(created_users)

        return Response(
            {
                "status": True if created_users else False,
                "message": f"{len(created_users)} customers successfully uploaded.",
                "created_count": len(created_users),
                "skipped_count": len(errors),
                "errors": errors,
            },
            status=status.HTTP_201_CREATED if created_users else status.HTTP_400_BAD_REQUEST
        )


# ===========================================================================
# 4 & 5) ROLE APIS
# ===========================================================================

class RoleListAPIView(generics.ListAPIView):
    """
    4) Roles listing API.
    """
    queryset = Role.objects.filter(is_deleted=False)
    serializer_class = RoleSerializer
    permission_classes = [permissions.IsAuthenticated]


class RoleCreateAPIView(generics.CreateAPIView):
    """
    5) Roles Creation API (Only users with role_id = 5 allowed).
    """
    queryset = Role.objects.all()
    serializer_class = RoleSerializer
    permission_classes = [IsRoleIdFive]


class RoleRetrieveUpdateDestroyAPIView(generics.RetrieveUpdateDestroyAPIView):
    """
    5) Roles Updation/Deletion API (Only users with role_id = 5 allowed).
    """
    queryset = Role.objects.filter(is_deleted=False)
    serializer_class = RoleSerializer
    permission_classes = [IsRoleIdFive]

    def perform_destroy(self, instance):
        """Standard ORM delete(). Depends on Role model's SoftDeleteMixin implementation."""
        instance.delete()


# ===========================================================================
# CUSTOMER ADDRESS
# ===========================================================================

class AddressListCreateAPIView(generics.ListCreateAPIView):
    """
    GET: /addresses/ (Fetch logged-in user's addresses automatically)
    POST: Create a new address (Auto-assigned to logged-in user)
    """
    serializer_class = AddressSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user, is_deleted=False)

    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)
        return Response({
            "status": True,
            "message": "Addresses fetched successfully",
            "data": serializer.data
        }, status=status.HTTP_200_OK)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(user=self.request.user)
        return Response({
            "status": True,
            "message": "Address saved successfully",
            "data": serializer.data
        }, status=status.HTTP_201_CREATED)


class AddressRetrieveUpdateDestroyAPIView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET, PUT, DELETE for a specific address using its ID
    """
    serializer_class = AddressSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = 'id'
    lookup_url_kwarg = 'address_id'

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user, is_deleted=False)

    def perform_destroy(self, instance):
        ip = get_client_ip(self.request)
        if hasattr(instance, 'soft_delete'):
            instance.soft_delete(ip=ip)
        else:
            instance.delete()