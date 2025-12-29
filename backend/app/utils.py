import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any, Tuple

import emails  # type: ignore
import jwt
import requests
from fastapi import UploadFile, HTTPException
from jinja2 import Template
from jwt.exceptions import InvalidTokenError


from app.core.config import settings


@dataclass
class EmailData:
    html_content: str
    subject: str


def render_email_template(*, template_name: str, context: dict[str, Any]) -> str:
    template_str = (
        Path(__file__).parent / "email-templates" / "build" / template_name
    ).read_text()
    html_content = Template(template_str).render(context)
    return html_content


def send_email(
    *,
    email_to: str,
    subject: str = "",
    html_content: str = "",
) -> None:
    if not settings.emails_enabled:
        logging.error("Emails not enabled! SMTP_HOST and EMAILS_FROM_EMAIL must be set.")
        raise Exception("no provided configuration for email variables")
    
    assert settings.emails_enabled, "no provided configuration for email variables"
    message = emails.Message(
        subject=subject,
        html=html_content,
        mail_from=(settings.EMAILS_FROM_NAME, settings.EMAILS_FROM_EMAIL),
    )
    smtp_options = {"host": settings.SMTP_HOST, "port": settings.SMTP_PORT}
    if settings.SMTP_TLS:
        smtp_options["tls"] = True
    elif settings.SMTP_SSL:
        smtp_options["ssl"] = True
    if settings.SMTP_USER:
        smtp_options["user"] = settings.SMTP_USER
    if settings.SMTP_PASSWORD:
        smtp_options["password"] = settings.SMTP_PASSWORD
    response = message.send(to=email_to, smtp=smtp_options)
    logging.info(f"send email result: {response}")


def generate_test_email(email_to: str) -> EmailData:
    project_name = settings.PROJECT_NAME
    subject = f"{project_name} - Test email"
    assets_base_url = "https://athleo-storage-erg8e3gecfa0fpcf.z01.azurefd.net/share/EMAIL_ASSETS"
    html_content = render_email_template(
        template_name="test_email.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "email": email_to,
            "banner_image_url": f"{assets_base_url}/banner.png",
            "logo_image_url": f"{assets_base_url}/logo.png",
        },
    )
    return EmailData(html_content=html_content, subject=subject)


def generate_reset_password_email(email_to: str, email: str, token: str) -> EmailData:
    project_name = settings.PROJECT_NAME
    subject = f"{project_name} - Password recovery for user {email}"
    link = f"https://creator.athleo.ai/reset-password?token={token}"
    assets_base_url = "https://athleo-storage-erg8e3gecfa0fpcf.z01.azurefd.net/share/EMAIL_ASSETS"
    html_content = render_email_template(
        template_name="reset_password.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "username": email,
            "email": email_to,
            "valid_hours": settings.EMAIL_RESET_TOKEN_EXPIRE_HOURS,
            "link": link,
            "banner_image_url": f"{assets_base_url}/banner.png",
            "logo_image_url": f"{assets_base_url}/logo.png",
        },
    )
    return EmailData(html_content=html_content, subject=subject)


def generate_new_account_email(
    email_to: str, username: str, verification_link: str
) -> EmailData:
    project_name = settings.PROJECT_NAME
    subject = f"{project_name} - New account for user {username}"
    assets_base_url = "https://athleo-storage-erg8e3gecfa0fpcf.z01.azurefd.net/share/EMAIL_ASSETS"
    html_content = render_email_template(
        template_name="new_account.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "username": username,
            "email": email_to,
            "verification_link": verification_link,
            "banner_image_url": f"{assets_base_url}/banner.png",
            "logo_image_url": f"{assets_base_url}/logo.png",
        },
    )
    return EmailData(html_content=html_content, subject=subject)


def generate_oauth_magic_link_email(
    email_to: str,
    username: str,
    link: str,
    title: str,
    message: str,
    button_text: str,
) -> EmailData:
    project_name = settings.PROJECT_NAME
    assets_base_url = "https://athleo-storage-erg8e3gecfa0fpcf.z01.azurefd.net/share/EMAIL_ASSETS"
    html_content = render_email_template(
        template_name="oauth_magic_link.html",
        context={
            "project_name": project_name,
            "title": title,
            "username": username,
            "message": message,
            "button_text": button_text,
            "link": link,
            "banner_image_url": f"{assets_base_url}/banner.png",
            "logo_image_url": f"{assets_base_url}/logo.png",
        },
    )
    return EmailData(html_content=html_content, subject=title)

def generate_temp_password_email(
    email_to: str, username: str, temp_password: str, login_link: str
) -> EmailData:
    project_name = settings.PROJECT_NAME
    subject = f"{project_name} - Temporary password for user {username}"
    assets_base_url = "https://athleo-storage-erg8e3gecfa0fpcf.z01.azurefd.net/share/EMAIL_ASSETS"
    html_content = render_email_template(
        template_name="temp_password.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "username": username,
            "email": email_to,
            "temp_password": temp_password,
            "login_link": login_link,
            "banner_image_url": f"{assets_base_url}/banner.png",
            "logo_image_url": f"{assets_base_url}/logo.png",
        },
    )
    return EmailData(html_content=html_content, subject=subject)


def generate_upload_complete_email(
    email_to: str,
    username: str,
    editor_url: str,
    video_names: list[str] = None,
) -> EmailData:
    project_name = settings.PROJECT_NAME
    subject = f"{project_name} - Your footage is ready!"

    # Define default assets and links (you should host these on a CDN)
    # For now, these are set to placeholders or example URLs
    assets_base_url = "https://athleo-storage-erg8e3gecfa0fpcf.z01.azurefd.net/share/EMAIL_ASSETS"  # Replace with your actual CDN/hosting URL

    html_content = render_email_template(
        template_name="upload_complete.html",
        context={
            "project_name": project_name,
            "user_name": username,
            "desktop_editor_url": editor_url,
            "video_names": video_names or [],
            "banner_link_url": "https://athleo.ai",
            "banner_image_url": f"{assets_base_url}/banner.png",
            "athlete_image_url": f"{assets_base_url}/athlete.jpg",
            "parent_image_url": f"{assets_base_url}/parent.jpg",
            "coach_image_url": f"{assets_base_url}/coach.jpg",
            "logo_image_url": f"{assets_base_url}/logo.png",
            "quote_overlay_label_1": "Elite Athlete",
            "quote_text_1": "Athleo helped me get recruited by showing my best plays clearly.",
            "quote_overlay_label_2": "Sports Parent",
            "quote_text_2": "I can finally make highlight reels for my son without spending hours editing.",
            "quote_overlay_label_3": "Head Coach",
            "quote_text_3": "The automated tracking makes it so much easier to review game tape.",
        },
    )
    return EmailData(html_content=html_content, subject=subject)

def generate_password_reset_token(email: str) -> str:
    delta = timedelta(hours=settings.EMAIL_RESET_TOKEN_EXPIRE_HOURS)
    now = datetime.now()
    expires = now + delta
    exp = expires.timestamp()
    encoded_jwt = jwt.encode(
        {"exp": exp, "nbf": now, "sub": email},
        settings.SECRET_KEY,
        algorithm="HS256",
    )
    return encoded_jwt


def verify_password_reset_token(token: str) -> str | None:
    try:
        decoded_token = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        return str(decoded_token["sub"])
    except InvalidTokenError:
        return None


async def download_video_from_url(url: str) -> Tuple[UploadFile, int]:
    """
    Download a video from a URL and return it as a FastAPI UploadFile.
    Returns a tuple of (UploadFile, status_code) where status_code is:
    0: success
    -1: failed to fetch
    -2: invalid file type
    -3: file too large
    """
    try:
        response = requests.get(url, stream=True)
        response.raise_for_status()
        
        if response.status_code != 200:
            return None, -1
        
        if response.headers.get('Content-Type') != 'video/mp4':
            return None, -2
        
        content_size = int(response.headers.get('Content-Length', len(response.content)))
        if content_size > 300 * 1024 * 1024:  # 300MB limit
            return None, -3

        filename = 'downloaded-video.mp4'
        # Extract filename from Content-Disposition header
        content_disposition = response.headers.get('Content-Disposition')
        if content_disposition:
            parts = content_disposition.split(';')
            for part in parts:
                if 'filename=' in part:
                    filename = part.split('=')[1].strip().strip('"')
                    break
                
        if not filename.endswith('.mp4'):
            return None, -2

        # Create BytesIO object with the response content
        file = BytesIO(response.content)
        
        # Create UploadFile instance with correct parameters
        upload_file = UploadFile(
            filename=format_filename(filename),
            file=file,
            headers={'content-type': 'video/mp4'}  # Use headers instead of content_type
        )
        
        # Ensure file pointer is at start
        await upload_file.seek(0)
        
        return upload_file, 0

    except requests.RequestException:
        return None, -1


def format_filename(filename):
    # Split filename into name and extension
    name, extension = os.path.splitext(filename)
    if len(name) > 100:
        name = 'downloaded-video'
    
    # Format only the name part
    modified_name = name.replace(' ', '-')  # replace whitespace with hyphens
    modified_name = re.sub(r'[^\w\u4e00-\u9fff\-]', '-', modified_name)  # replace special characters except Chinese characters
    modified_name = re.sub(r'^-+|-+$', '', modified_name)  # remove leading/trailing hyphens
    
    # Combine formatted name with original extension
    modified_filename = modified_name + extension
    return modified_filename
    