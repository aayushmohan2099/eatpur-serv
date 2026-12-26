import io
from datetime import datetime
from decimal import Decimal
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment

from django.http import HttpResponse
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework import status

from shop.models import SaleOrder
from logistics.models import EkartShipment


class GSTR1ExportAPIView(APIView):
    """
    GSTR-1 Export & Table Preview API
    Fetches ALL PAID SaleOrders (including UNFULFILLED ones without EkartShipment).

    Query Params:
      - format: 'xlsx' (default) or 'json' (for React table)
      - start_date: YYYY-MM-DD (optional)
      - end_date: YYYY-MM-DD (optional)
    """
    permission_classes = [IsAuthenticated, IsAdminUser]

    def get(self, request, *args, **kwargs):
        start_date = request.query_params.get("start_date")
        end_date = request.query_params.get("end_date")
        export_format = request.query_params.get("format", "xlsx").lower()

        
        orders = (
            SaleOrder.objects.filter(payment_status="PAID")
            .prefetch_related("order_products__product")
            .order_by("created_at")
        )

       
        if start_date:
            try:
                s_date = datetime.strptime(start_date, "%Y-%m-%d").date()
                orders = orders.filter(created_at__date__gte=s_date)
            except ValueError:
                return Response(
                    {"error": "Invalid start_date format. Use YYYY-MM-DD."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if end_date:
            try:
                e_date = datetime.strptime(end_date, "%Y-%m-%d").date()
                orders = orders.filter(created_at__date__lte=e_date)
            except ValueError:
                return Response(
                    {"error": "Invalid end_date format. Use YYYY-MM-DD."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

       
        shipments_map = {
            s.sale_order_id: s
            for s in EkartShipment.objects.select_related("pickup_location_alias")
            .filter(is_deleted=False, sale_order__in=orders)
            .exclude(payment_mode="Pickup")
            .exclude(current_status="Cancelled")
        }

        
        rows = []
        seller_default_state = "Uttar Pradesh"  

        for order in orders:
            shipment = shipments_map.get(order.id)

            # Exact Financial Logic (5% flat GST, matching CreateShipmentView)
            total_amt = round(Decimal(str(order.total_amount or "0.00")), 2)
            taxable = round(total_amt / Decimal("1.05"), 2)
            tax_val = round(total_amt - taxable, 2)
            tax_rate = Decimal("5.00") if taxable > 0 else Decimal("0.00")

           
            order_items = list(order.order_products.all())
            if order_items:
                product_name = ", ".join(
                    f"{op.product.name} (x{op.quantity})" for op in order_items
                )
                total_qty = sum(op.quantity for op in order_items)
            elif shipment:
                product_name = shipment.products_desc
                total_qty = shipment.quantity
            else:
                product_name = "Eatpur Product"
                total_qty = 1

            # State & CGST/SGST vs IGST
            customer_state = (order.drop_state or "").strip()
            if not customer_state and shipment:
                customer_state = ((shipment.drop_location_json or {}).get("state") or "").strip()

            seller_state = seller_default_state
            if shipment and shipment.pickup_location_alias and shipment.pickup_location_alias.state:
                seller_state = shipment.pickup_location_alias.state.strip()

            if seller_state and customer_state and seller_state.lower() == customer_state.lower():
                cgst = round(tax_val / 2, 2)
                sgst = round(tax_val - cgst, 2)
                igst = Decimal("0.00")
            else:
                cgst = Decimal("0.00")
                sgst = Decimal("0.00")
                igst = tax_val

            # Invoice / Tracking Details
            if shipment:
                invoice_number = shipment.invoice_number or f"INV-{order.pk}"
                inv_date = shipment.invoice_date or order.created_at.date()
                tracking_id = shipment.tracking_id or ""
                hsn_code = shipment.hsn_code or ""
                payment_mode = shipment.payment_mode
            else:
                invoice_number = f"INV-{order.pk}"
                inv_date = order.created_at.date()
                tracking_id = "Not Shipped"
               
                payment_mode = "Prepaid"

            rows.append({
                "invoice_number": invoice_number,
                "invoice_date": inv_date.strftime("%d-%m-%Y") if inv_date else "",
                "order_number": f"EP-{order.pk}",
                "customer_name": order.consignee_name or "",
                "customer_phone": str(order.consignee_phone or ""),
                "state": customer_state or "N/A",
                "product_name": product_name,
                
                "quantity": total_qty,
                "taxable_amount": float(taxable),
                "tax_rate": float(tax_rate),
                "cgst": float(cgst),
                "sgst": float(sgst),
                "igst": float(igst),
                "tax_value": float(tax_val),
                "total_amount": float(total_amt),
                "payment_mode": payment_mode,
                "fulfillment_status": order.fulfillment_status or "UNFULFILLED",
                "tracking_id": tracking_id,
            })

        # 4. JSON Response (Frontend React Table ke liye)
        if export_format == "json":
            return Response(
                {
                    "count": len(rows),
                    "results": rows,
                },
                status=status.HTTP_200_OK,
            )

        # 5. Excel (.xlsx) Response
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "GSTR-1 Sales Report"

        headers = [
            "Invoice Number",
            "Invoice Date",
            "Order Number",
            "Customer Name",
            "Customer Phone",
            "Place of Supply (State)",
            "Product Name / Description",
           
            "Quantity",
            "Taxable Amount (₹)",
            "Tax Rate (%)",
            "CGST (₹)",
            "SGST (₹)",
            "IGST (₹)",
            "Total Tax Value (₹)",
            "Total Invoice Price (₹)",
            "Payment Mode",
            "Fulfillment Status",
            "Tracking ID",
        ]

        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        center_align = Alignment(horizontal="center", vertical="center")

        ws.append(headers)
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center_align

        for item in rows:
            ws.append([
                item["invoice_number"],
                item["invoice_date"],
                item["order_number"],
                item["customer_name"],
                item["customer_phone"],
                item["state"],
                item["product_name"],
               
                item["quantity"],
                item["taxable_amount"],
                item["tax_rate"],
                item["cgst"],
                item["sgst"],
                item["igst"],
                item["tax_value"],
                item["total_amount"],
                item["payment_mode"],
                item["fulfillment_status"],
                item["tracking_id"],
            ])

        for column_cells in ws.columns:
            max_length = max(len(str(cell.value or "")) for cell in column_cells)
            col_letter = column_cells[0].column_letter
            ws.column_dimensions[col_letter].width = min(max_length + 3, 45)

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        filename = f"GSTR1_Report_{start_date or 'ALL'}_to_{end_date or 'TODAY'}.xlsx"
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response