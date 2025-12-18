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
    Retrieve all products from the database.
    """
    # Count total products
    count_statement = select(func.count()).select_from(Product)
    count = session.exec(count_statement).one()

    # Get products with pagination
    statement = select(Product).offset(skip).limit(limit)
    products = session.exec(statement).all()

    return ProductsPublic(data=products, count=count)


@router.get("/{product_id}", response_model=ProductPublic)
def read_product(session: SessionDep, product_id: str) -> Any:
    """
    Get a specific product by ID.
    """
    product = session.get(Product, product_id)
    if not product:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Product not found")
    
    return product
