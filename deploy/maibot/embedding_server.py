"""在回环地址为麦麦提供本地中文语义向量，不保存输入、地址或认证头。"""
import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path


MODEL = 'bge-small-zh-v1.5'
FILES = {
    'tokenizer.json': '48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26',
    'model_quantized.onnx': '15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc',
}


def encoder(directory):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    for file, digest in FILES.items():
        with (directory / file).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                raise ValueError('向量模型文件校验失败')
    tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json'))
    tokenizer.enable_truncation(max_length=512)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    session = ort.InferenceSession(str(directory / 'model_quantized.onnx'), sess_options=options,
                                   providers=['CPUExecutionProvider'])

    def encode(text):
        tokens = tokenizer.encode(text)
        # BGE 使用 CLS 向量。长摘要按模型窗口分段，避免只检索到开头的内容。
        count = 0
        vector = np.zeros(512, dtype=np.float32)
        for part in (tokens, *tokens.overflowing):
            inputs = {name: np.asarray([values], dtype=np.int64) for name, values in (
                ('input_ids', part.ids), ('attention_mask', part.attention_mask), ('token_type_ids', part.type_ids))}
            cls = session.run(['last_hidden_state'], inputs)[0][0, 0]
            count += len(part.ids)
            vector += cls * (max(1, len(part.ids) - 2) / np.linalg.norm(cls))
        return (vector / np.linalg.norm(vector)).tolist(), count

    return encode


def embeddings(payload, encode):
    if (not isinstance(payload, dict) or payload.get('model') != MODEL
            or payload.get('encoding_format', 'float') != 'float' or payload.get('dimensions', 512) != 512):
        raise ValueError
    texts = payload.get('input')
    if isinstance(texts, str):
        texts = [texts]
    if not isinstance(texts, list) or not texts or not all(isinstance(t, str) and t.strip() for t in texts):
        raise ValueError
    data, total = [], 0
    for i, text in enumerate(texts):
        vector, count = encode(text)
        data.append(dict(object='embedding', index=i, embedding=vector))
        total += count
    return dict(object='list', data=data, model=MODEL, usage=dict(prompt_tokens=total, total_tokens=total))


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != '/v1/embeddings':
            return self.send_error(404)
        if not hmac.compare_digest(self.headers.get('Authorization', '').encode(), self.server.auth):
            return self.send_error(401)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 1024 * 1024 or self.headers.get_content_type() != 'application/json':
                raise ValueError
            result = embeddings(json.loads(self.rfile.read(length)), self.server.encode)
            body = json.dumps(result, allow_nan=False).encode()
        except (ValueError, RecursionError):
            return self.send_error(400)
        except Exception:
            return self.send_error(500)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        print(f"project=sothis-mai model={MODEL} requests=1 tokens={result['usage']['total_tokens']} usd=0",
              flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('model', type=Path)
    parser.add_argument('gateway', type=Path)
    parser.add_argument('--port', type=int, default=18813)
    args = parser.parse_args()
    token = json.loads(args.gateway.read_bytes())['model_token']
    if not isinstance(token, str) or not token.isascii() or not token.isalnum() or len(token) < 32:
        raise SystemExit('麦麦本机凭据无效')
    with HTTPServer(('127.0.0.1', args.port), Handler) as server:
        server.auth = ('Bearer ' + token).encode()
        server.encode = encoder(args.model)
        server.serve_forever()
