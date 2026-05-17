import os
from google_auth_oauthlib.flow import InstalledAppFlow

# สิทธิ์การเข้าถึงปฏิทินและงาน
SCOPES = [
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/tasks'
]

def main():
    print("กำลังเตรียมตัวเชื่อมต่อ Google...")
    
    # ลบไฟล์เก่าทิ้งถ้ามี (กันบั๊ก)
    if os.path.exists('token.json'):
        os.remove('token.json')
        print("ลบไฟล์ token.json อันเก่าทิ้งแล้ว")

    # เริ่มระบบขอสิทธิ์
    flow = InstalledAppFlow.from_client_secrets_file('google_credentials.json', SCOPES)
    
    # กำหนดพอร์ตให้ชัดเจนไปเลย (ใช้พอร์ต 8080 แทน)
    print("กำลังเปิดหน้าต่าง Browser...")
    creds = flow.run_local_server(port=8080, access_type='offline', prompt='consent')
    
    # เซฟไฟล์
    with open('token.json', 'w') as token:
        token.write(creds.to_json())
        
    print("✅ สร้างไฟล์ token.json สำเร็จแล้ว! ปิดสคริปต์นี้แล้วไปรัน Uvicorn ต่อได้เลยครับ")

if __name__ == '__main__':
    main()