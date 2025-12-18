from datetime import datetime, timedelta
import json
import os
from azure.storage.blob import BlobServiceClient, ContentSettings, generate_blob_sas, BlobSasPermissions, generate_container_sas, ContainerSasPermissions
from typing import Optional
from jinja2 import Template
from pathlib import Path
from loguru import logger
from app.core.config import settings

def get_blob_service_client_account_key():
    # For uploads, always use the direct storage account URL, not Front Door
    storage_account_name = os.getenv("AZURE_STORAGE_ACCOUNT_NAME", "athleostorage")
    direct_account_url = f"https://{storage_account_name}.blob.core.windows.net"
    
    shared_access_key = os.getenv("AZURE_STORAGE_ACCESS_KEY")
    credential = shared_access_key
    if not shared_access_key:
        raise ValueError("AZURE_STORAGE_ACCESS_KEY environment variable is not set.")
    
    # Create the BlobServiceClient object using direct storage URL
    blob_service_client = BlobServiceClient(direct_account_url, credential=credential)

    return blob_service_client


def get_audio_content_type(file_extension):
    content_type_map = {
        'mp3': 'audio/mpeg',
        'wav': 'audio/wav',
        'ogg': 'audio/ogg',
        'aac': 'audio/aac',
        'flac': 'audio/flac',
        'm4a': 'audio/mp4'
    }
    return content_type_map.get(file_extension.lower(), 'audio/mpeg')


def upload_audio_to_blob_storage(audio_file, 
                                folder_name, 
                                audio_name, 
                                content_type=None,
                                container_name="audio-data"):
    blob_service_client = get_blob_service_client_account_key()
    audio_blob_path = f"{folder_name}/{audio_name}"
    audio_blob_client = blob_service_client.get_blob_client(container=container_name, blob=audio_blob_path)
    audio_blob_client.upload_blob(audio_file, overwrite=True, content_settings=ContentSettings(content_type=content_type))


def upload_file_to_blob_storage(video_file, 
                                folder_name, 
                                video_name_ext=None, 
                                container_name=settings.AZURE_STORAGE_CONTAINER_NAME, 
                                playable=False, 
                                thumbnail_file=None):
    blob_service_client = get_blob_service_client_account_key()

    if not playable:
        # upload raw video
        # folder path: video_id/video_name/video_file.filename
        raw_video_blob_path = f"{folder_name}/{video_name_ext}"
        raw_video_blob_client = blob_service_client.get_blob_client(container=container_name, blob=raw_video_blob_path)
        raw_video_blob_client.upload_blob(video_file, overwrite=True, content_settings=ContentSettings(content_type="video/mp4"))
    else:
        # upload thumbnail
        thumbnail_blob_path = f"{folder_name}/thumbnail.jpg"
        thumbnail_blob_client = blob_service_client.get_blob_client(container=container_name, blob=thumbnail_blob_path)
        thumbnail_bytes = thumbnail_file.file.read()  # Read the thumbnail content as bytes
        thumbnail_blob_client.upload_blob(thumbnail_bytes, overwrite=True, content_settings=ContentSettings(content_type="image/jpeg"))
        
        # upload video
        video_blob_path = f"{folder_name}/{video_file.filename.split('.')[0]}.mp4"
        video_blob_client = blob_service_client.get_blob_client(container=container_name, blob=video_blob_path)
        video_bytes = video_file.file.read()  # Read the video content as bytes
        video_blob_client.upload_blob(video_bytes, overwrite=True, content_settings=ContentSettings(content_type="video/mp4"))
        
        # Reset file positions after reading
        video_file.file.seek(0)
        thumbnail_file.file.seek(0)
        
        # upload html
        html_blob_path = f"{folder_name}/index.html"
        html_blob_client = blob_service_client.get_blob_client(container=container_name, blob=html_blob_path)
        
        html_template_str = (Path(__file__).parent.parent / "api" / "html-templates" / "index.html").read_text()
        template = Template(html_template_str)
        html_content = template.render(project_name=video_file.filename.split('.')[0], request_id=folder_name)
        html_blob_client.upload_blob(html_content, overwrite=True, content_settings=ContentSettings(content_type="text/html"))


def send_user_state_to_azure_storage(data):
    videoId = data.get('videoId')
    gameId = data.get('gameId')
    userState = data.get('userState')
    
    try:
        return upload_user_state(userState, gameId, videoId)
    except Exception as e:
        return 0
    
    
def upload_user_state(user_state, folder_name, video_id, container_name=settings.AZURE_STORAGE_CONTAINER_NAME):
    user_state_json = json.dumps(user_state)
    blob_service_client = get_blob_service_client_account_key()

    
    # List blobs in the user_state directory
    user_state_folder_path = f"{folder_name}/{video_id}/user_state/"
    container_client = blob_service_client.get_container_client(container_name)
    blobs = list(container_client.list_blobs(name_starts_with=user_state_folder_path))
    
    # Check if there are more than 5 files
    if len(blobs) > 5:
        # Sort blobs by last modified time
        blobs.sort(key=lambda b: b.last_modified)
        # Delete the oldest file
        oldest_blob = blobs[0]
        container_client.delete_blob(oldest_blob.name)

    current_time = datetime.now().strftime("%m%d%H%M%S")
    blob_path = f"{folder_name}/{video_id}/user_state/user_state-{current_time}.json"
    blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_path)
    blob_client.upload_blob(user_state_json, overwrite=True, content_settings=ContentSettings(content_type="application/json"))
    return blob_client.url


def download_blob_content(blob_path, container_name=settings.AZURE_STORAGE_CONTAINER_NAME):
    """
    Download content from Azure Blob Storage.
    Returns tuple of (content, content_type).
    For JSON files, content will be parsed dict. For others, raw bytes.
    """
    blob_service_client = get_blob_service_client_account_key()
    logger.info(f"Downloading blob from {blob_path} in container {container_name}")
    blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_path)

    try:
        # Download the blob content
        blob_data = blob_client.download_blob().readall()
        
        # If JSON file, parse and return the data
        if blob_path.endswith('.json'):
            return json.loads(blob_data), 'application/json'
        
        # For other files, return raw bytes
        return blob_data, 'application/octet-stream'
            
    except Exception as e:
        raise ValueError(f"Failed to fetch blob: {str(e)}")


def delete_blob_folder(folder_name: str, container_name: str = settings.AZURE_STORAGE_CONTAINER_NAME):
    """
    Delete all blobs in a folder (video_id directory) from Azure Blob Storage.
    
    Parameters:
    - folder_name: The folder/prefix to delete (e.g., video_id)
    - container_name: Azure Blob Storage container name
    """
    blob_service_client = get_blob_service_client_account_key()
    container_client = blob_service_client.get_container_client(container_name)
    
    try:
        # List all blobs with the folder prefix
        blobs = container_client.list_blobs(name_starts_with=folder_name)
        
        # Delete each blob
        deleted_count = 0
        for blob in blobs:
            container_client.delete_blob(blob.name)
            deleted_count += 1
            logger.debug(f"Deleted blob: {blob.name}")
        
        logger.info(f"Deleted {deleted_count} blobs from folder {folder_name} in container {container_name}")
        return deleted_count
    except Exception as e:
        logger.error(f"Failed to delete blob folder {folder_name}: {str(e)}")
        raise ValueError(f"Failed to delete blob folder: {str(e)}")



def generate_blob_sas_url(
    blob_path: str,
    container_name: str = settings.AZURE_STORAGE_CONTAINER_NAME,
    expiry_minutes: int = 15,
    as_attachment: bool = False,
    filename: Optional[str] = None,
    content_type: Optional[str] = None,
) -> str:
    """
    Generate a time-limited SAS URL for a blob so clients can access it directly.

    Parameters
    - blob_path: Path to the blob within the container
    - container_name: Azure Blob Storage container name
    - expiry_minutes: Minutes until the SAS expires
    - as_attachment: If True, set Content-Disposition to attachment with optional filename
    - filename: Optional filename for Content-Disposition
    - content_type: Optional content type override on the SAS URL

    Returns
    - A full URL including SAS token
    """
    account_url = os.getenv("AZURE_ACCOUNT_URL")
    if not account_url:
        raise ValueError("AZURE_ACCOUNT_URL environment variable is not set.")

    shared_access_key = os.getenv("AZURE_STORAGE_ACCESS_KEY")
    if not shared_access_key:
        raise ValueError("AZURE_STORAGE_ACCESS_KEY environment variable is not set.")

    # Get account name from the storage account name (not from URL parsing)
    # For Front Door or custom domains, we need the actual storage account name
    storage_account_name = os.getenv("AZURE_STORAGE_ACCOUNT_NAME")
    if not storage_account_name:
        # Fallback: try to extract from blob service client if URL is standard format
        try:
            blob_service_client = get_blob_service_client_account_key()
            storage_account_name = blob_service_client.account_name
        except:
            raise ValueError("AZURE_STORAGE_ACCOUNT_NAME environment variable is required when using Front Door or custom domains.")

    content_disposition = None
    if as_attachment:
        safe_filename = filename or os.path.basename(blob_path)
        content_disposition = f'attachment; filename="{safe_filename}"'

    sas_token = generate_blob_sas(
        account_name=storage_account_name,
        container_name=container_name,
        blob_name=blob_path,
        account_key=shared_access_key,
        permission=BlobSasPermissions(read=True),
        expiry=datetime.utcnow() + timedelta(minutes=expiry_minutes),
        content_type=content_type,
        content_disposition=content_disposition,
    )

    # Ensure we don't end up with a double slash
    account_url = account_url.rstrip('/')
    blob_path_clean = blob_path.lstrip('/')
    return f"{account_url}/{container_name}/{blob_path_clean}?{sas_token}"


def generate_upload_sas_url(
    blob_path: str,
    container_name: str = settings.AZURE_STORAGE_CONTAINER_NAME,
    expiry_minutes: int = 60,
    content_type: str = "video/mp4",
    enable_block_upload: bool = True
) -> str:
    """
    Generate a time-limited SAS URL for direct upload from client to Azure Blob Storage.
    
    Supports parallel block uploads for faster large file uploads when enable_block_upload=True.

    Parameters
    - blob_path: Path to the blob within the container
    - container_name: Azure Blob Storage container name
    - expiry_minutes: Minutes until the SAS expires (default 60 minutes)
    - content_type: Content type for the blob (default video/mp4)
    - enable_block_upload: Enable block blob permissions for parallel uploads (default True)

    Returns
    - A full URL including SAS token with write, create, and block permissions
    """
    shared_access_key = os.getenv("AZURE_STORAGE_ACCESS_KEY")
    if not shared_access_key:
        raise ValueError("AZURE_STORAGE_ACCESS_KEY environment variable is not set.")

    storage_account_name = os.getenv("AZURE_STORAGE_ACCOUNT_NAME")
    if not storage_account_name:
        raise ValueError("AZURE_STORAGE_ACCOUNT_NAME environment variable is not set.")

    # Generate SAS token with write, create, and optionally add/tag permissions for block uploads
    # Block uploads require: write (for Put Block), create (for new blob), add (for appending blocks)
    permissions = BlobSasPermissions(
        write=True, 
        create=True,
        add=enable_block_upload,  # Required for Put Block List
        tag=enable_block_upload   # Optional: allows setting blob tags
    )
    
    sas_token = generate_blob_sas(
        account_name=storage_account_name,
        container_name=container_name,
        blob_name=blob_path,
        account_key=shared_access_key,
        permission=permissions,
        expiry=datetime.utcnow() + timedelta(minutes=expiry_minutes),
        content_type=content_type,
    )

    # Use direct storage account URL for uploads (not Front Door)
    direct_account_url = f"https://{storage_account_name}.blob.core.windows.net"
    blob_path_clean = blob_path.lstrip('/')
    return f"{direct_account_url}/{container_name}/{blob_path_clean}?{sas_token}"