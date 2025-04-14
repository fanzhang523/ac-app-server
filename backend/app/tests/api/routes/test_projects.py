import requests


BASE_URL = "http://localhost:8000/api/v1/project/"


def test_create_project():
    token = 'Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJleHAiOjE3MzQ5NDg0NjcsInN1YiI6IjEifQ._GZOeXqomKJZX49x-lO45dPVGg0-VPsymXc4DrwM_gs'
    headers = {'Authorization': token}
    data = {
        "name": "Test Project11"
    }
    response = requests.post(BASE_URL, headers=headers, json=data)
    print(response.json())
    
    
    
def test_get_project():
    token = 'Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJleHAiOjE3MzQ5NDg0NjcsInN1YiI6IjEifQ._GZOeXqomKJZX49x-lO45dPVGg0-VPsymXc4DrwM_gs'
    headers = {'Authorization': token}
    response = requests.get(f"{BASE_URL}1", headers=headers)
    print(response.json())


if __name__ == "__main__":
    test_create_project()
    # test_get_project()
    