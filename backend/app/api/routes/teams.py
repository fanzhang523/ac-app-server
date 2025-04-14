from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import select
from typing import List, Any

from app.api.deps import CurrentUser, SessionDep
from app.models import Message, Team, TeamCreate, TeamMembership, TeamMemberPublic, TeamPublic, TeamUpdate, User


router = APIRouter()

@router.post("/", response_model=TeamPublic)
def create_team(
    session: SessionDep,
    current_user: CurrentUser,
    team_in: TeamCreate,
) -> Any:
    team = Team.model_validate(team_in)
    # First save the team to get an ID
    session.add(team)
    session.commit()
    session.refresh(team)
    
    # Now create the team membership with the valid team ID
    team_membership = TeamMembership(
        team_id=team.id,
        user_id=current_user.id,
        role="manager"
    )
    session.add(team_membership)
    session.commit()
    session.refresh(team)
    
    # Create properly formatted manager object
    manager = TeamMemberPublic(
        id=current_user.id,
        user_id=current_user.id,
        team_id=team.id,
        role="manager",
        name=current_user.full_name,
        user_email=current_user.email,
        user_full_name=current_user.full_name,
        joined_at=team.created_at
    )
    
    # Return the team with the creator as manager
    return TeamPublic(
        id=team.id,
        name=team.name,
        description=team.description,
        created_at=team.created_at,
        members=[],
        managers=[manager],
        member_count=0,
        manager_count=1
    )

@router.get("/{team_id}", response_model=TeamPublic)
def get_team(
    team_id: int,
    session: SessionDep,
    current_user: CurrentUser,
) -> TeamPublic:
    team = session.get(Team, team_id)
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    
    # check if the current user is a member of this team
    membership = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
        .where(TeamMembership.user_id == current_user.id)
    ).first()
    
    if not membership:
        raise HTTPException(status_code=403, detail="Access denied")
    
    # get all members of this team with their user information
    memberships_with_users = session.exec(
        select(TeamMembership, User)
        .join(User, TeamMembership.user_id == User.id)
        .where(TeamMembership.team_id == team_id)
    ).all()
    
    members = []
    managers = []
    
    for membership, user in memberships_with_users:
        member_data = {
            "user_id": user.id,
            "team_id": team_id,
            "role": membership.role,
            "joined_at": membership.joined_at,
            "user_email": user.email,
            "user_full_name": user.full_name
        }
        if membership.role == "manager":
            managers.append(member_data)
        else:
            members.append(member_data)
    
    return TeamPublic(
        id=team.id,
        name=team.name,
        description=team.description,
        created_at=team.created_at,
        members=members,
        managers=managers
    )
    
@router.put("/{team_id}")
def update_team(
    team_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    team_in: TeamUpdate,
) -> TeamPublic:
    """
    Update the name of a team.
    """
    team = session.get(Team, team_id)
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    # get the team manager
    manager_check = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
        .where(TeamMembership.role == "manager")
    ).first()
    if not (current_user.is_superuser or manager_check):
        raise HTTPException(status_code=400, detail="Not enough permissions")
    
    team_data = team_in.model_dump(exclude_unset=True)
    for key, value in team_data.items():
        setattr(team, key, value)
    
    session.add(team)
    session.commit()
    session.refresh(team)
    return get_team(team_id, session, current_user)

@router.delete("/{team_id}")
def delete_team(
    team_id: int,
    session: SessionDep,
    current_user: CurrentUser,
) -> Message:
    team = session.get(Team, team_id)
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    
    # check if the current user is a manager of this team
    manager_check = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
        .where(TeamMembership.user_id == current_user.id)
        .where(TeamMembership.role == "manager")
    ).first()
    if not (manager_check or current_user.is_superuser):
        raise HTTPException(status_code=403, detail="Access denied")
    
    # delete all memberships of this team
    memberships = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
    ).all()
    for membership in memberships:
        session.delete(membership)
    
    session.delete(team)
    session.commit()
    return Message(message="Team deleted successfully")

@router.post("/{team_id}/members/{user_id}")
def add_team_member(
    team_id: int,
    user_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    role: str = "member",
) -> TeamPublic:
    """
    Add a user to a team. Only team managers can add members.
    """
    # Check if current user is a manager of this team
    manager_check = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
        .where(TeamMembership.user_id == current_user.id)
        .where(TeamMembership.role == "manager")
    ).first()
    print(current_user.is_superuser, manager_check)
    if not (current_user.is_superuser or manager_check):
        raise HTTPException(
            status_code=403,
            detail="Only team managers can add members"
        )

    # Create new membership
    membership = TeamMembership(
        team_id=team_id,
        user_id=user_id,
        role=role
    )
    session.add(membership)
    session.commit()
    session.refresh(membership)

    return get_team(team_id, session, current_user)

@router.delete("/{team_id}/members/{user_id}")
def remove_team_member(
    team_id: int,
    user_id: int,
    session: SessionDep,
    current_user: CurrentUser,
) -> TeamPublic:
    """
    Remove a member from a team. Only managers can remove members.
    """
    # Check if current user is a manager
    manager_check = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
        .where(TeamMembership.user_id == current_user.id)
        .where(TeamMembership.role == "manager")
    ).first()
    
    if not (manager_check or current_user.is_superuser):
        raise HTTPException(
            status_code=403,
            detail="Only team managers can remove members"
        )

    membership = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
        .where(TeamMembership.user_id == user_id)
    ).first()
    
    if not membership:
        raise HTTPException(
            status_code=404,
            detail="Member not found"
        )

    session.delete(membership)
    session.commit()
    return get_team(team_id, session, current_user)