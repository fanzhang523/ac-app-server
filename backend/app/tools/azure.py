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


def copy_blob_from_url(
    source_url: str,
    blob_path: str,
    container_name: str = settings.AZURE_STORAGE_CONTAINER_NAME,
    content_type: str = "video/mp4",
    timeout_seconds: int = 300
) -> dict:
    """
    Copy a file directly from a source URL to Azure Blob Storage.
    
    This uses Azure's native copy-from-URL capability, which means:
    - The data does NOT pass through your server
    - Azure fetches directly from the source URL
    - Much faster and uses no server memory/bandwidth
    
    Requirements:
    - Source URL must be publicly accessible (or a signed URL)
    - Source must allow anonymous read access
    
    Parameters:
    - source_url: The publicly accessible URL to copy from
    - blob_path: Destination path in blob storage
    - container_name: Azure Blob Storage container name
    - content_type: Content type for the blob
    - timeout_seconds: Max time to wait for copy (default 5 min)
    
    Returns:
    - dict with 'success', 'copy_status', and optionally 'error'
    """
    import time
    
    blob_service_client = get_blob_service_client_account_key()
    blob_client = blob_service_client.get_blob_client(
        container=container_name, 
        blob=blob_path
    )
    
    try:
        # Start the async copy operation
        # Azure will fetch directly from source_url
        copy_result = blob_client.start_copy_from_url(
            source_url,
            metadata={"source_url": source_url[:200]},  # Store source for reference (truncated)
        )
        
        copy_status = copy_result.get('copy_status', 'pending')
        copy_id = copy_result.get('copy_id')
        
        logger.info(f"Started copy from URL - blob: {blob_path}, copy_id: {copy_id}, status: {copy_status}")
        
        # Poll for completion (copy can be async for large files)
        start_time = time.time()
        while copy_status == 'pending':
            if time.time() - start_time > timeout_seconds:
                # Abort the copy if it takes too long
                blob_client.abort_copy(copy_id)
                return {
                    'success': False, 
                    'copy_status': 'aborted',
                    'error': f'Copy timed out after {timeout_seconds} seconds'
                }
            
            time.sleep(1)
            props = blob_client.get_blob_properties()
            copy_status = props.copy.status if props.copy else 'unknown'
        
        if copy_status == 'success':
            # Set content type after copy completes
            blob_client.set_http_headers(ContentSettings(content_type=content_type))
            logger.info(f"Copy completed successfully - blob: {blob_path}")
            return {'success': True, 'copy_status': 'success'}
        else:
            error_msg = f"Copy failed with status: {copy_status}"
            logger.error(f"{error_msg} - blob: {blob_path}")
            return {'success': False, 'copy_status': copy_status, 'error': error_msg}
            
    except Exception as e:
        logger.error(f"Failed to copy from URL to blob {blob_path}: {str(e)}")
        return {'success': False, 'copy_status': 'failed', 'error': str(e)}


def stream_upload_from_url(
    source_url: str,
    blob_path: str,
    container_name: str = settings.AZURE_STORAGE_CONTAINER_NAME,
    content_type: str = "video/mp4",
    chunk_size: int = 4 * 1024 * 1024,  # 4MB chunks
    max_size_bytes: int = 300 * 1024 * 1024,  # 300MB limit
    progress_callback: Optional[callable] = None  # Callback for progress updates: (bytes_uploaded, total_bytes, percentage)
) -> dict:
    """
    Stream upload from a URL to Azure Blob Storage.
    
    This streams data in chunks, using minimal memory. Use this as a fallback
    when copy_blob_from_url doesn't work (e.g., source requires authentication
    that Azure can't handle).
    
    Parameters:
    - source_url: The URL to download from
    - blob_path: Destination path in blob storage
    - container_name: Azure Blob Storage container name
    - content_type: Content type for the blob
    - chunk_size: Size of chunks to stream (default 4MB)
    - max_size_bytes: Maximum file size allowed
    - progress_callback: Optional callback function(bytes_uploaded, total_bytes, percentage) for progress updates
    
    Returns:
    - dict with 'success', 'size_bytes', 'filename', and optionally 'error'
    """
    import requests
    
    blob_service_client = get_blob_service_client_account_key()
    blob_client = blob_service_client.get_blob_client(
        container=container_name, 
        blob=blob_path
    )
    
    try:
        # Make streaming request
        response = requests.get(source_url, stream=True, timeout=30)
        response.raise_for_status()
        
        # Check content type
        response_content_type = response.headers.get('Content-Type', '')
        if 'video' not in response_content_type and not response_content_type.startswith('application/octet-stream'):
            return {
                'success': False, 
                'error': f'Invalid content type: {response_content_type}'
            }
        
        # Check content length if available
        content_length = int(response.headers.get('Content-Length', 0))
        if content_length > max_size_bytes:
            return {
                'success': False, 
                'error': f'File too large: {content_length} bytes (max: {max_size_bytes})'
            }
        
        # Extract filename
        filename = 'downloaded-video.mp4'
        content_disposition = response.headers.get('Content-Disposition', '')
        if 'filename=' in content_disposition:
            for part in content_disposition.split(';'):
                if 'filename=' in part:
                    filename = part.split('=')[1].strip().strip('"')
                    break
        
        # Track progress during download/upload
        total_downloaded = 0
        last_milestone = 0  # Track last emitted milestone (0, 25, 50, 75)
        
        # Create a generator that yields chunks from the response with progress tracking
        def chunk_generator():
            nonlocal total_downloaded, last_milestone
            for chunk in response.iter_content(chunk_size=chunk_size):
                if chunk:
                    total_downloaded += len(chunk)
                    if total_downloaded > max_size_bytes:
                        raise ValueError(f'File exceeds max size of {max_size_bytes} bytes')
                    
                    # Report progress only at 25%, 50%, 75% milestones to prevent event flooding
                    if progress_callback and content_length > 0:
                        percentage = (total_downloaded / content_length) * 100
                        current_milestone = int(percentage // 25) * 25
                        if current_milestone > last_milestone and current_milestone < 100:
                            last_milestone = current_milestone
                            try:
                                progress_callback(total_downloaded, content_length, float(current_milestone))
                            except Exception as e:
                                logger.warning(f"Progress callback error: {e}")
                    
                    yield chunk
        
        # Upload using the streaming generator
        # Azure SDK handles chunked upload internally
        blob_client.upload_blob(
            chunk_generator(),
            overwrite=True,
            content_settings=ContentSettings(content_type=content_type),
            max_concurrency=4  # Parallel upload threads
        )
        
        # Get final blob size
        props = blob_client.get_blob_properties()
        final_size = props.size
        
        # Report 100% completion
        if progress_callback:
            try:
                progress_callback(final_size, final_size, 100)
            except Exception as e:
                logger.warning(f"Progress callback error on completion: {e}")
        
        logger.info(f"Stream upload completed - blob: {blob_path}, size: {final_size}")
        return {
            'success': True, 
            'size_bytes': final_size,
            'filename': filename
        }
        
    except requests.RequestException as e:
        logger.error(f"Failed to fetch from URL: {str(e)}")
        return {'success': False, 'error': f'Failed to fetch URL: {str(e)}'}
    except Exception as e:
        logger.error(f"Failed to stream upload to blob {blob_path}: {str(e)}")
        return {'success': False, 'error': str(e)}


def smart_upload_from_url(
    source_url: str,
    blob_path: str,
    container_name: str = settings.AZURE_STORAGE_CONTAINER_NAME,
    content_type: str = "video/mp4",
    chunk_size: int = 4 * 1024 * 1024,
    max_size_bytes: int = 300 * 1024 * 1024,
    progress_callback: Optional[callable] = None  # Callback for progress updates
) -> dict:
    """
    Upload from URL to Azure Blob Storage using streaming with progress tracking.
    
    Uses stream_upload_from_url which supports real-time progress callbacks.
    
    Parameters:
    - source_url: The URL to upload from
    - blob_path: Destination path in blob storage
    - container_name: Azure Blob Storage container name
    - content_type: Content type for the blob
    - chunk_size: Size of chunks for streaming (default 4MB)
    - max_size_bytes: Maximum file size allowed (default 300MB)
    - progress_callback: Optional callback function(bytes_uploaded, total_bytes, percentage) for progress updates
    
    Returns:
    - dict with 'success', 'size_bytes', 'filename', and optionally 'error'
    """
    logger.info(f"Starting stream upload from URL to blob: {blob_path}")
    
    # Use streaming upload for progress tracking support
    stream_result = stream_upload_from_url(
        source_url=source_url,
        blob_path=blob_path,
        container_name=container_name,
        content_type=content_type,
        chunk_size=chunk_size,
        max_size_bytes=max_size_bytes,
        progress_callback=progress_callback
    )
    
    if stream_result['success']:
        logger.info(f"Stream upload succeeded - blob: {blob_path}")
    else:
        logger.error(f"Stream upload failed - blob: {blob_path}, error: {stream_result.get('error')}")
    
    return stream_result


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