from typing import Any

from fastapi import APIRouter
from sqlmodel import func, select

from app.api.deps import SessionDep
from app.models import Product, ProductPublic, ProductsPublic

router = APIRouter()


@router.get("/", response_model=ProductsPublic)
def read_products(
    session: SessionDep, skip: int = 0, limit: int = 100
) -> Any:
    """
    Retrieve all active products from the database (excludes soft-deleted).
    """
    # Count total active products (date_deleted IS NULL)
    count_statement = select(func.count()).select_from(Product).where(Product.date_deleted == None)
    count = session.exec(count_statement).one()

    # Get active products with pagination
    statement = select(Product).where(Product.date_deleted == None).offset(skip).limit(limit)
    products = session.exec(statement).all()

    return ProductsPublic(data=products, count=count)


@router.get("/{product_id}", response_model=ProductPublic)
def read_product(session: SessionDep, product_id: str) -> Any:
    """
    Get a specific product by ID (excludes soft-deleted).
    """
    from fastapi import HTTPException

    product = session.get(Product, product_id)
    if not product or product.date_deleted is not None:
        raise HTTPException(status_code=404, detail="Product not found")

    return product
