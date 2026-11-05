import librosa 
import numpy as np 

class KeywordFeatureExtractor:
    def __init__(self, sample_rate=16000, window_size_ms=30, hop_size_ms=2, n_mels=40):
        self.sample_rate = sample_rate 
        self.n_fft = int(sample_rate * window_size_ms / 1000)
        self.hop_length = int(sample_rate * hop_size_ms / 1000)
        self.n_mels = n_mels

        # this precomputes the mel filterbank matrix 

        self.mel_basis = librosa.filters.mel(
        sr=sample_rate,
        n_fft=self.n_fft,
        n_mels=n_mels,
        fmin=0,
        fmax=sample_rate / 2
        )

    def extract(self, audio):

        stft = librosa.stft(
            audio, 
            n_fft = self.n_fft, 
            hop_length = self.hop_length,
            window = 'hann'
        )







        
