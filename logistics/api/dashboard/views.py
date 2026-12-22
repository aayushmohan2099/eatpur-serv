from collections import defaultdict
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db import models
from django.db.models import F, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from inventory.models import ProductMedia
from shop.models import OrderProduct, OrderTransaction, SaleOrder
from user.models import CustomUser


def _calc_growth(current, previous):
    current = float(current or 0)
    previous = float(previous or 0)
    if previous == 0:
        return 100.0 if current > 0 else 0.0
    return round(((current - previous) / previous) * 100, 1)


def _date_bounds(start_date, end_date, is_datetime_field):
    if not is_datetime_field:
        return start_date, end_date
    start_dt = datetime.combine(start_date, time.min)
    end_dt = datetime.combine(end_date, time.max)
    if settings.USE_TZ:
        tz = timezone.get_current_timezone()
        start_dt = timezone.make_aware(start_dt, tz)
        end_dt = timezone.make_aware(end_dt, tz)
    return start_dt, end_dt


def _build_sparkline(daily_map, start_date, end_date, buckets=6):
    total_days = (end_date - start_date).days + 1
    if total_days <= 0:
        return [0] * buckets

    values = [
        float(daily_map.get(start_date + timedelta(days=i), 0))
        for i in range(total_days)
    ]
    if total_days <= buckets:
        return [round(v, 2) for v in values]

    result = []
    for i in range(buckets):
        left = (i * total_days) // buckets
        right = ((i + 1) * total_days) // buckets
        result.append(round(sum(values[left:right]), 2))
    return result


class AdminMainDashboardView(APIView):
    """
    GET /api/shop/admin/dashboard/?days=30&chart_range=this_month

    Query Params:
    - days: KPI aur Top Products ka window (default: 30, range: 1-365)
    - chart_range: this_month | last_month | last_3_months
    """

    permission_classes = [permissions.IsAdminUser]

    # Agar SaleOrder.payment_status mein koi aur final/ignored status ho to yahan add kar dein
    NON_PENDING_STATUSES = ["PAID", "FAILED", "CANCELLED", "REFUNDED"]

    def get(self, request):
        try:
            days = max(1, min(int(request.query_params.get("days", 30)), 365))
        except (ValueError, TypeError):
            days = 30

        chart_range = request.query_params.get("chart_range", "this_month").lower()
        today = timezone.localdate()

        # KPI / Top Products time windows
        curr_end_date = today
        curr_start_date = today - timedelta(days=days - 1)
        prev_end_date = curr_start_date - timedelta(days=1)
        prev_start_date = prev_end_date - timedelta(days=days - 1)

        # Auto-detect whether SaleOrder.order_date is DateTimeField or DateField
        order_date_field = SaleOrder._meta.get_field("order_date")
        is_order_dt = isinstance(order_date_field, models.DateTimeField)
        order_day_expr = TruncDate("order_date") if is_order_dt else F("order_date")

        curr_start, curr_end = _date_bounds(curr_start_date, curr_end_date, is_order_dt)
        prev_start, prev_end = _date_bounds(prev_start_date, prev_end_date, is_order_dt)

        base_orders = SaleOrder.objects.filter(is_deleted=False)
        curr_orders = base_orders.filter(order_date__gte=curr_start, order_date__lte=curr_end)
        prev_orders = base_orders.filter(order_date__gte=prev_start, order_date__lte=prev_end)

        # -------------------------------------------------------------------
        # 1. KPI CARDS + MINI BAR CHART (SPARKLINE) DATA
        # -------------------------------------------------------------------
        curr_paid_orders = curr_orders.filter(payment_status="PAID")
        prev_paid_orders = prev_orders.filter(payment_status="PAID")

        curr_revenue = float(curr_paid_orders.aggregate(total=Sum("total_amount"))["total"] or 0)
        prev_revenue = float(prev_paid_orders.aggregate(total=Sum("total_amount"))["total"] or 0)

        curr_order_count = curr_orders.count()
        prev_order_count = prev_orders.count()

        curr_pending_qs = curr_orders.exclude(payment_status__in=self.NON_PENDING_STATUSES)
        prev_pending_qs = prev_orders.exclude(payment_status__in=self.NON_PENDING_STATUSES)
        curr_pending_count = curr_pending_qs.count()
        prev_pending_count = prev_pending_qs.count()

        # New Customers (CustomUser mein date_joined ya created_at auto-detect)
        user_field_names = {f.name for f in CustomUser._meta.fields}
        user_date_name = "created_at" if "created_at" in user_field_names else "date_joined"
        is_user_dt = isinstance(CustomUser._meta.get_field(user_date_name), models.DateTimeField)
        u_curr_start, u_curr_end = _date_bounds(curr_start_date, curr_end_date, is_user_dt)
        u_prev_start, u_prev_end = _date_bounds(prev_start_date, prev_end_date, is_user_dt)

        curr_customers_qs = CustomUser.objects.filter(
            **{f"{user_date_name}__gte": u_curr_start, f"{user_date_name}__lte": u_curr_end}
        )
        prev_customers_qs = CustomUser.objects.filter(
            **{f"{user_date_name}__gte": u_prev_start, f"{user_date_name}__lte": u_prev_end}
        )
        curr_customers = curr_customers_qs.count()
        prev_customers = prev_customers_qs.count()

        # Single-query daily maps for KPI mini bar charts
        rev_daily_map = {
            row["day"]: row["val"] or 0
            for row in curr_paid_orders.annotate(day=order_day_expr)
            .values("day")
            .annotate(val=Sum("total_amount"))
            if row["day"]
        }
        orders_daily_map = {
            row["day"]: row["val"] or 0
            for row in curr_orders.annotate(day=order_day_expr)
            .values("day")
            .annotate(val=models.Count("id"))
            if row["day"]
        }
        pending_daily_map = {
            row["day"]: row["val"] or 0
            for row in curr_pending_qs.annotate(day=order_day_expr)
            .values("day")
            .annotate(val=models.Count("id"))
            if row["day"]
        }
        user_day_expr = TruncDate(user_date_name) if is_user_dt else F(user_date_name)
        customers_daily_map = {
            row["day"]: row["val"] or 0
            for row in curr_customers_qs.annotate(day=user_day_expr)
            .values("day")
            .annotate(val=models.Count("id"))
            if row["day"]
        }

        kpis = {
            "total_revenue": {
                "value": round(curr_revenue, 2),
                "change_percent": _calc_growth(curr_revenue, prev_revenue),
                "sparkline": _build_sparkline(rev_daily_map, curr_start_date, curr_end_date),
            },
            "total_orders": {
                "value": curr_order_count,
                "change_percent": _calc_growth(curr_order_count, prev_order_count),
                "sparkline": _build_sparkline(orders_daily_map, curr_start_date, curr_end_date),
            },
            "new_customers": {
                "value": curr_customers,
                "change_percent": _calc_growth(curr_customers, prev_customers),
                "sparkline": _build_sparkline(customers_daily_map, curr_start_date, curr_end_date),
            },
            "pending_orders": {
                "value": curr_pending_count,
                "change_percent": _calc_growth(curr_pending_count, prev_pending_count),
                "sparkline": _build_sparkline(pending_daily_map, curr_start_date, curr_end_date),
            },
        }

        # -------------------------------------------------------------------
        # 2. REVENUE ANALYTICS CHART (Zero-filled dates for smooth curve)
        # -------------------------------------------------------------------
        if chart_range == "last_month":
            chart_end_date = today.replace(day=1) - timedelta(days=1)
            chart_start_date = chart_end_date.replace(day=1)
        elif chart_range == "last_3_months":
            chart_start_date = today - timedelta(days=89)
            chart_end_date = today
        else:  # this_month
            chart_start_date = today.replace(day=1)
            chart_end_date = today

        c_start, c_end = _date_bounds(chart_start_date, chart_end_date, is_order_dt)
        chart_rows = (
            base_orders.filter(
                payment_status="PAID",
                order_date__gte=c_start,
                order_date__lte=c_end,
            )
            .annotate(day=order_day_expr)
            .values("day")
            .annotate(revenue=Sum("total_amount"))
        )
        chart_map = {row["day"]: float(row["revenue"] or 0) for row in chart_rows if row["day"]}

        revenue_analytics = []
        peak = None
        cursor = chart_start_date
        while cursor <= chart_end_date:
            rev = round(chart_map.get(cursor, 0.0), 2)
            point = {
                "date": cursor.strftime("%d %b"),
                "iso_date": cursor.isoformat(),
                "revenue": rev,
            }
            revenue_analytics.append(point)
            if peak is None or rev > peak["revenue"]:
                peak = point
            cursor += timedelta(days=1)

        # -------------------------------------------------------------------
        # 3. TOP PRODUCTS (Top 4 paid SKUs + growth % + trend sparkline)
        # -------------------------------------------------------------------
        top_products_qs = list(
            OrderProduct.objects.filter(
                sale_order__is_deleted=False,
                sale_order__payment_status="PAID",
                sale_order__order_date__gte=curr_start,
                sale_order__order_date__lte=curr_end,
                product__isnull=False,
            )
            .values("product_id", "product__name", "product__discounted_price")
            .annotate(
                total_sold=Sum("quantity"),
                total_revenue=Sum("subtotal"),
            )
            .order_by("-total_sold", "-total_revenue")[:4]
        )

        top_product_ids = [row["product_id"] for row in top_products_qs]

        # Previous period quantities in one query
        prev_sold_map = {
            row["product_id"]: row["prev_sold"] or 0
            for row in OrderProduct.objects.filter(
                sale_order__is_deleted=False,
                sale_order__payment_status="PAID",
                sale_order__order_date__gte=prev_start,
                sale_order__order_date__lte=prev_end,
                product_id__in=top_product_ids,
            )
            .values("product_id")
            .annotate(prev_sold=Sum("quantity"))
        }

        # Product thumbnail images (excluding soft-deleted media)
        image_map = {}
        for media in ProductMedia.objects.filter(
            product_id__in=top_product_ids,
            is_deleted=False,
        ).order_by("id"):
            if media.product_id not in image_map and media.image:
                image_map[media.product_id] = request.build_absolute_uri(media.image.url)

        # Daily sales trend per product for mini sparkline
        prod_day_expr = (
            TruncDate("sale_order__order_date")
            if is_order_dt
            else F("sale_order__order_date")
        )
        prod_daily_maps = defaultdict(dict)
        for row in (
            OrderProduct.objects.filter(
                sale_order__is_deleted=False,
                sale_order__payment_status="PAID",
                sale_order__order_date__gte=curr_start,
                sale_order__order_date__lte=curr_end,
                product_id__in=top_product_ids,
            )
            .annotate(day=prod_day_expr)
            .values("product_id", "day")
            .annotate(qty=Sum("quantity"))
        ):
            if row["day"]:
                prod_daily_maps[row["product_id"]][row["day"]] = row["qty"] or 0

        top_products = []
        for row in top_products_qs:
            pid = row["product_id"]
            sold = row["total_sold"] or 0
            top_products.append({
                "id": pid,
                "name": row["product__name"],
                "price": round(float(row["product__discounted_price"] or 0), 2),
                "image": image_map.get(pid),
                "total_sold": sold,
                "total_revenue": round(float(row["total_revenue"] or 0), 2),
                "growth_percent": _calc_growth(sold, prev_sold_map.get(pid, 0)),
                "sparkline": _build_sparkline(prod_daily_maps[pid], curr_start_date, curr_end_date),
            })

        # -------------------------------------------------------------------
        # 4. RECENT ORDERS (Latest 5 + payment info from OrderTransaction)
        # -------------------------------------------------------------------
        recent_order_qs = list(
            base_orders.select_related("session__user").order_by("-order_date", "-id")[:5]
        )
        recent_order_ids = [o.id for o in recent_order_qs]

        latest_tx_map = {}
        for tx in (
            OrderTransaction.objects.filter(sale_order_id__in=recent_order_ids)
            .select_related("processor", "status")
            .order_by("-transaction_date", "-id")
        ):
            if tx.sale_order_id not in latest_tx_map:
                latest_tx_map[tx.sale_order_id] = tx

        recent_orders = []
        for idx, order in enumerate(recent_order_qs, start=1):
            user = order.session.user if order.session_id else None
            tx = latest_tx_map.get(order.id)

            recent_orders.append({
                "serial": idx,
                "id": order.id,
                "order_number": f"#ORD-{order.id}",
                "date": order.order_date.strftime("%d/%m/%Y") if order.order_date else None,
                "customer_name": user.username if user else (order.consignee_name or "Guest"),
                "customer_phone": user.mobile if user else (order.consignee_phone or "N/A"),
                "amount": round(float(order.total_amount or 0), 2),
                "payment": (
                    tx.processor.processor_type or tx.processor.processor_name
                    if tx and tx.processor_id
                    else None
                ),
                "payment_status": order.payment_status,
                "fulfillment_status": order.fulfillment_status,
            })

        # -------------------------------------------------------------------
        # 5. RECENT GRIEVANCES (Wire once Grievance/Support model is confirmed)
        # Expected item shape:
        # {"id": 1, "ticket_id": "#GRV-1245", "title": "...", "status": "Open", "time_ago": "2h ago"}
        # -------------------------------------------------------------------
        recent_grievances = []

        return Response(
            {
                "filters": {
                    "days": days,
                    "chart_range": chart_range,
                },
                "kpis": kpis,
                "revenue_analytics": {
                    "points": revenue_analytics,
                    "peak": peak,
                },
                "top_products": top_products,
                "recent_orders": recent_orders,
                "recent_grievances": recent_grievances,
            },
            status=status.HTTP_200_OK,
        )