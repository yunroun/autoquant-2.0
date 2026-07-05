#!/bin/bash
echo "======================================"
echo "🚀 AutoQuant 2.0 AWS Ubuntu 셋업 스크립트"
echo "======================================"

# 1. 시스템 업데이트 및 필수 패키지 설치
echo "🔄 1. 패키지 목록 업데이트 중..."
sudo apt-get update -y
sudo apt-get install -y python3 python3-pip python3-venv git curl build-essential

# 2. Node.js 및 PM2 설치 (프로세스 24시간 가동 매니저)
echo "🟢 2. Node.js 및 PM2 설치 중..."
curl -fsSL https://deb.nodesource.com/setup_18.x | sudo -E bash -
sudo apt-get install -y nodejs
sudo npm install -g pm2

# 3. 파이썬 가상환경 세팅 및 의존성 설치
echo "🐍 3. 파이썬 환경 세팅 및 라이브러리 설치 중..."
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# 4. PM2로 봇 가동
echo "▶️ 4. PM2를 통한 봇 백그라운드 가동 시작..."
pm2 start ecosystem.config.js
pm2 save
pm2 startup | tail -n 1 > startup.sh && sudo bash startup.sh
rm startup.sh

echo "======================================"
echo "✅ 모든 세팅이 완료되었습니다! 봇이 24시간 가동됩니다."
echo "pm2 logs : 봇 로그 실시간 확인"
echo "pm2 status : 봇 구동 상태 확인"
echo "======================================"
