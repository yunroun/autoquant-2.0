import torch
import torch.nn as nn

class PricePredictorLSTM(nn.Module):
    def __init__(self, input_size, hidden_size=64, num_layers=2, dropout=0.2):
        super(PricePredictorLSTM, self).__init__()
        self.hidden_size = hidden_size
        self.num_layers = num_layers
        
        # LSTM 레이어 (시계열 데이터의 순차적 특징 학습)
        self.lstm = nn.LSTM(
            input_size=input_size,
            hidden_size=hidden_size,
            num_layers=num_layers,
            batch_first=True,
            dropout=dropout if num_layers > 1 else 0
        )
        
        # Batch Normalization (학습 안정화)
        self.bn = nn.BatchNorm1d(hidden_size)
        
        # 완전 연결 계층 (Fully Connected Layers)
        self.fc1 = nn.Linear(hidden_size, 32)
        self.relu = nn.ReLU()
        self.dropout = nn.Dropout(dropout)
        self.fc2 = nn.Linear(32, 1)
        
        # 이진 분류 (상승/하락 확률)
        self.sigmoid = nn.Sigmoid()

    def forward(self, x):
        # x shape: (batch_size, sequence_length, input_size)
        h0 = torch.zeros(self.num_layers, x.size(0), self.hidden_size).to(x.device)
        c0 = torch.zeros(self.num_layers, x.size(0), self.hidden_size).to(x.device)
        
        out, _ = self.lstm(x, (h0, c0))
        
        # 마지막 시점(t=sequence_length)의 출력만 사용
        out = out[:, -1, :]
        
        # Batch Normalization (단일 샘플인 경우 eval 모드가 아니면 에러가 발생하므로 shape 체크)
        if out.size(0) > 1 or not self.training:
            out = self.bn(out)
        out = self.fc1(out)
        out = self.relu(out)
        out = self.dropout(out)
        out = self.fc2(out)
        out = self.sigmoid(out)
        
        return out
