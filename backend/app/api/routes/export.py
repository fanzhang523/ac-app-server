from typing import Any

from fastapi import APIRouter, HTTPException
from sqlmodel import func, select

from app.api.deps import CurrentUser, SessionDep
from app.models import Export, ExportCreate, ExportPublic, ExportUpdate, Message

router = APIRouter()

@router.post("/", response_model=ExportPublic)
def create_export(
    *, session: SessionDep, current_user: CurrentUser, export_in: ExportCreate
) -> Any:
    """
    Create new export.
    """
    export = Export.model_validate(export_in)
    export.user_id = current_user.id
    export.project_id = export_in.project_id
    session.add(export)
    session.commit()
    session.refresh(export)

    return export


@router.put("/{id}", response_model=ExportPublic)
def update_export(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    id: int,
    export_in: ExportUpdate,
) -> Any:
    """
    Update an export.
    """
    export = session.get(Export, id)
    if not export:
        raise HTTPException(status_code=404, detail="Export not found")
    if not current_user.is_superuser and (export.user_id != current_user.id):
        raise HTTPException(status_code=400, detail="Not enough permissions")
    
    export_data = export_in.dict(exclude_unset=True)
    for key, value in export_data.items():
        setattr(export, key, value)
            
    session.add(export)
    session.commit()
    session.refresh(export)
    return export
