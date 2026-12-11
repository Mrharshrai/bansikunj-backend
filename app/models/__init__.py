"""SQLAlchemy ORM models.

Importing this package registers every model on ``Base.metadata``, which is what
Alembic's autogenerate compares against the live database.
"""
from .address import Address
from .admin_audit_log import AdminAuditLog
from .banner import Banner
from .cart_item import CartItem
from .category import Category
from .coupon import (
    Coupon,
    CouponApplicableCategory,
    CouponApplicableProduct,
    CouponDiscountType,
    CouponUsage,
    coupon_discount_type_enum,
)
from .inventory_movement import (
    InventoryMovement,
    InventoryMovementType,
    InventoryReason,
)
from .newsletter import NewsletterSource, NewsletterSubscription
from .order import (
    ALLOWED_TRANSITIONS,
    CANCELLABLE_STATUSES,
    Order,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
    PaymentMethod,
)
from .payment import Payment, PaymentRefund, PaymentStatus, RefundStatus
from .product import Product
from .product_image import ProductImage
from .product_review import ProductReview
from .refresh_token import RefreshToken
from .testimonial import Testimonial
from .user import Role, User

__all__ = [
    "User",
    "Role",
    "Address",
    "AdminAuditLog",
    "RefreshToken",
    "Category",
    "Banner",
    "Product",
    "ProductImage",
    "ProductReview",
    "CartItem",
    "Coupon",
    "CouponApplicableCategory",
    "CouponApplicableProduct",
    "CouponDiscountType",
    "CouponUsage",
    "NewsletterSource",
    "NewsletterSubscription",
    "InventoryMovement",
    "InventoryMovementType",
    "InventoryReason",
    "Order",
    "OrderItem",
    "OrderStatus",
    "OrderStatusHistory",
    "PaymentMethod",
    "Payment",
    "PaymentRefund",
    "PaymentStatus",
    "RefundStatus",
    "Testimonial",
    "ALLOWED_TRANSITIONS",
    "CANCELLABLE_STATUSES",
]
