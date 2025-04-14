import requests

BASE_URL = "http://localhost:8000/api/v1/videos/upload"
STAGING_URL = "https://sportsbuddy-service-v2-staging.azurewebsites.net/api/v1/videos/upload"
TOKEN = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJleHAiOjE3MzY4Mjk4MDEsInN1YiI6IjEifQ.-z_8Tif4VhMeVhgti2n7SmhqTlGUDryDejMaii4f24M'

def test_upload():
    access_token = 'Bearer ' + TOKEN
    headers = {
        'Authorization': access_token,
    }

    files = {
        'project_id': (None, 20),
        'tier': (None, '2'),
        'sports_type': (None, 'basketball'),
        'debug': (None, 0),
        'video_trim_start': (None, '-1.0'),
        'video_trim_end': (None, '-1.0'),
        'video_file': ('Branding.mp4', open('/home/sportsxr/dev/sportsbuddy-app-ML-pipeline/video/Branding.mp4', 'rb'), 'video/mp4')
    }

    response = requests.post(STAGING_URL, headers=headers, files=files)
    print(response.json())
    

if __name__ == "__main__":
    test_upload()