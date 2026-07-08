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

# 4. 가상 메모리(Swap) 2GB 설정 (OOM 방지)
echo "💾 4. 가상 메모리(Swap) 2GB 증설 중 (메모리 부족 방지)..."
if ! grep -q "swapfile" /etc/fstab; then
    sudo fallocate -l 2G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
    echo "✅ 스왑 메모리 2GB 설정 완료!"
else
    echo "✅ 스왑 메모리가 이미 설정되어 있습니다."
fi

# 5. PM2로 봇 가동
echo "▶️ 5. PM2를 통한 봇 백그라운드 가동 시작..."
pm2 start ecosystem.config.js
pm2 save
sudo env PATH=$PATH:/usr/bin pm2 startup ubuntu -u $USER --hp $HOME

echo "======================================"
echo "✅ 모든 세팅이 완료되었습니다! 봇이 24시간 가동됩니다."
echo "pm2 logs : 봇 로그 실시간 확인"
echo "pm2 status : 봇 구동 상태 확인"
echo "======================================"
