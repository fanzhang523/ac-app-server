from datetime import datetime
import json
import os
from azure.storage.blob import BlobServiceClient, ContentSettings
from jinja2 import Template
from pathlib import Path
from loguru import logger
from app.core.config import settings
def get_blob_service_client_account_key():
    account_url = os.getenv("AZURE_ACCOUNT_URL")
    shared_access_key = os.getenv("AZURE_STORAGE_ACCESS_KEY")
    credential = shared_access_key
    if not shared_access_key:
        raise ValueError("AZURE_STORAGE_ACCESS_KEY environment variable is not set.")
    # Create the BlobServiceClient object
    blob_service_client = BlobServiceClient(account_url, credential=credential)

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