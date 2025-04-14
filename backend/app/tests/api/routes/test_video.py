import requests

BASE_URL = "http://localhost:8000/api/v1/videos"
TOKEN = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJleHAiOjE3MzYxNDQ4MTUsInN1YiI6IjEifQ.Dx1V-gjbpE8HlmxEYezjxzkyCV-YHSA2t39gSZkxF1Y'

def test_progress():
    access_token = 'Bearer ' + TOKEN
    headers = {
        'Authorization': access_token,
    }

    response = requests.get(BASE_URL + "/progress/?video_id=1590&type=mask", headers=headers)
    print(response.json())
    
def test_fetch():
    access_token = 'Bearer ' + TOKEN
    headers = {
        'Authorization': access_token,
    }
    response = requests.get(BASE_URL + "/1593/fetch?file_type=video", headers=headers)
    print(response)

if __name__ == "__main__":
    # test_progress()
    test_fetch()