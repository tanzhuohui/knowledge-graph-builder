import re
import os
import yaml
import csv

from src.identity import make_chunk_id, make_doc_id, make_source_doc_id


class DocumentChunker:
    IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif'}
    # 允许分块抽取的扩展名白名单；其余（视频/老版 Office 等二进制）直接跳过，
    # 避免把二进制当文本读取导致 UnicodeDecodeError 崩溃整个管线。
    SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | {
        '.md', '.txt', '.csv', '.docx', '.xlsx', '.pptx', '.pdf',
    }
    # 匹配代理字符（surrogate characters, U+D800-U+DFFF）
    SURROGATE_PATTERN = re.compile(r'[\ud800-\udfff]')

    def __init__(self, config_path=None):
        self.config = self._load_config(config_path)

    def _clean_surrogates(self, text):
        """移除文本中的代理字符（U+D800-U+DFFF），这些字符在 UTF-8 中无效"""
        if not isinstance(text, str):
            return text
        return self.SURROGATE_PATTERN.sub('', text)

    def _clean_chunks(self, chunks):
        """清理 chunks 列表中所有 text 字段的代理字符"""
        for chunk in chunks:
            if 'text' in chunk:
                chunk['text'] = self._clean_surrogates(chunk['text'])
        return chunks

    def _load_config(self, path):
        if path is None:
            path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "chunking_config.yaml",
            )
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)["chunking"]

    def chunk_file(self, filepath, doc_id=None):
        """根据文件类型分块，支持 md/txt/csv/docx/xlsx/pptx/pdf/图片。
        不在白名单中的格式（视频、老版 Office 等二进制）直接跳过并返回空列表，
        避免把二进制当文本读取导致 UnicodeDecodeError 崩溃整个管线。
        """
        ext = os.path.splitext(filepath)[1].lower()
        if ext not in self.SUPPORTED_EXTENSIONS:
            print(f"  [SKIP] 不支持的文件格式，跳过: {os.path.basename(filepath)} ({ext})", flush=True)
            return []
        doc_id = doc_id or make_doc_id(filepath)
        if ext == '.csv':
            chunks = self.chunk_csv(filepath, doc_id=doc_id)
        elif ext == '.docx':
            chunks = self.chunk_docx(filepath, doc_id=doc_id)
        elif ext == '.xlsx':
            chunks = self.chunk_xlsx(filepath, doc_id=doc_id)
        elif ext == '.pptx':
            chunks = self.chunk_pptx(filepath, doc_id=doc_id)
        elif ext == '.pdf':
            chunks = self.chunk_pdf(filepath, doc_id=doc_id)
        elif ext in self.IMAGE_EXTENSIONS:
            chunks = self.chunk_image(filepath, doc_id=doc_id)
        else:
            with open(filepath, "r", encoding="utf-8") as f:
                text = f.read()
            chunks = self.chunk_text(text, os.path.basename(filepath), doc_id=doc_id)
        return self._clean_chunks(chunks)

    def chunk_csv(self, filepath, doc_id=None):
        """将 CSV 文件按行转换为文本块，每行作为一个 chunk"""
        chunks = []
        source = os.path.basename(filepath)
        doc_id = doc_id or make_doc_id(filepath)
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                headers = reader.fieldnames
                if not headers:
                    return chunks
                
                for i, row in enumerate(reader):
                    # 将每行转换为可读文本描述
                    parts = [f"行 {i+1}:"]
                    for h in headers:
                        val = row.get(h, '').strip()
                        if val:
                            parts.append(f"{h}={val}")
                    text = ", ".join(parts)
                    chunks.append({
                        "id": make_chunk_id(doc_id, "row", i),
                        "doc_id": doc_id,
                        "source": source,
                        "index": i,
                        "text": text,
                        "word_count": self._measure(text),
                    })
        except Exception as e:
            print(f"  CSV 解析错误 {filepath}: {e}")
        return chunks

    def chunk_docx(self, filepath, doc_id=None):
        """将 .docx 文件按段落分块"""
        from docx import Document
        source = os.path.basename(filepath)
        doc_id = doc_id or make_doc_id(filepath)
        doc = Document(filepath)
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        text = "\n\n".join(paragraphs)
        return self.chunk_text(text, source, doc_id=doc_id)

    def chunk_xlsx(self, filepath, doc_id=None):
        """将 .xlsx 文件每行转为一个文本块"""
        from openpyxl import load_workbook
        source = os.path.basename(filepath)
        doc_id = doc_id or make_doc_id(filepath)
        wb = load_workbook(filepath, read_only=True, data_only=True)
        chunks = []
        for ws in wb.worksheets:
            sheet_name = ws.title
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            headers = [str(h) if h is not None else "" for h in rows[0]]
            for i, row in enumerate(rows[1:], start=2):
                parts = [f"Sheet={sheet_name}, 行 {i}:"]
                for h, val in zip(headers, row):
                    if val is not None:
                        parts.append(f"{h}={val}")
                text = ", ".join(parts)
                if text.strip():
                    chunks.append({
                        "id": make_chunk_id(doc_id, f"{sheet_name}_row", i),
                        "doc_id": doc_id,
                        "source": source,
                        "index": len(chunks),
                        "text": text,
                        "word_count": self._measure(text),
                    })
        return chunks

    def chunk_pptx(self, filepath, doc_id=None):
        """将 .pptx 文件按幻灯片分块，每页为一个 chunk"""
        from pptx import Presentation
        source = os.path.basename(filepath)
        doc_id = doc_id or make_doc_id(filepath)
        prs = Presentation(filepath)
        chunks = []
        for i, slide in enumerate(prs.slides, start=1):
            texts = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        t = para.text.strip()
                        if t:
                            texts.append(t)
            if texts:
                text = "\n".join(texts)
                chunks.append({
                    "id": make_chunk_id(doc_id, "slide", i),
                    "doc_id": doc_id,
                    "source": source,
                    "index": i - 1,
                    "text": text,
                    "word_count": self._measure(text),
                })
        if not chunks:
            chunks.append({
                "id": make_chunk_id(doc_id, "empty"),
                "doc_id": doc_id,
                "source": source,
                "index": 0,
                "text": "",
                "word_count": 0,
            })
        return chunks

    def chunk_pdf(self, filepath, doc_id=None):
        """将 PDF 文件按页分块"""
        from pypdf import PdfReader
        source = os.path.basename(filepath)
        doc_id = doc_id or make_doc_id(filepath)
        reader = PdfReader(filepath)
        chunks = []
        for i, page in enumerate(reader.pages):
            text = page.extract_text()
            if text and text.strip():
                chunks.append({
                    "id": make_chunk_id(doc_id, "page", i),
                    "doc_id": doc_id,
                    "source": source,
                    "index": i,
                    "text": text.strip(),
                    "word_count": self._measure(text),
                })
        if not chunks:
            chunks.append({
                "id": make_chunk_id(doc_id, "empty"),
                "doc_id": doc_id,
                "source": source,
                "index": 0,
                "text": "",
                "word_count": 0,
            })
        return chunks

    def chunk_image(self, filepath, doc_id=None):
        """将图片文件转为单 chunk，携带 image_path 供视觉模型处理"""
        source = os.path.basename(filepath)
        doc_id = doc_id or make_doc_id(filepath)
        return [{
            "id": make_chunk_id(doc_id, "image", 0),
            "doc_id": doc_id,
            "source": source,
            "index": 0,
            "text": f"[Image file: {source}]",
            "word_count": 4,
            "image_path": os.path.abspath(filepath),
        }]

    def chunk_text(self, text, source="unknown", doc_id=None):
        doc_id = doc_id or make_source_doc_id(source)
        strategy = self.config.get("strategy", "fixed")
        if strategy == "fixed":
            return self._fixed_chunk(text, source, doc_id)
        elif strategy == "sliding_window":
            return self._sliding_window(text, source, doc_id)
        else:
            return self._fixed_chunk(text, source, doc_id)

    def _measure(self, text):
        """字符长度：中文和英文均按字符计数，避免中文全归为一个词的问题"""
        return len(text.strip())

    def _fixed_chunk(self, text, source, doc_id=None):
        doc_id = doc_id or make_source_doc_id(source)
        chunk_size = self.config.get("chunk_size", 3000)
        overlap = self.config.get("overlap", 500)
        separator = self.config.get("separator", "\n\n")

        paragraphs = text.split(separator)
        chunks = []
        current = []
        current_len = 0

        for para in paragraphs:
            para_len = self._measure(para)
            if current_len + para_len > chunk_size and current:
                chunks.append("\n\n".join(current))
                tail = current[-1] if len(current) > 1 else ""
                current = [tail, para] if tail else [para]
                current_len = self._measure(tail) + para_len
            else:
                current.append(para)
                current_len += para_len

        if current:
            chunks.append("\n\n".join(current))

        return [
            {
                "id": make_chunk_id(doc_id, "chunk", i),
                "doc_id": doc_id,
                "source": source,
                "index": i,
                "text": chunk.strip(),
                "word_count": self._measure(chunk),
            }
            for i, chunk in enumerate(chunks)
            if chunk.strip()
        ]

    def _sliding_window(self, text, source, doc_id=None):
        doc_id = doc_id or make_source_doc_id(source)
        chunk_size = self.config.get("chunk_size", 3000)
        overlap = self.config.get("overlap", 500)
        step = max(1, chunk_size - overlap)
        chunks = []

        for start in range(0, len(text), step):
            slice_text = text[start:start + chunk_size]
            if not slice_text:
                break
            chunks.append({
                "id": make_chunk_id(doc_id, "chunk", len(chunks)),
                "doc_id": doc_id,
                "source": source,
                "index": len(chunks),
                "text": slice_text.strip(),
                "word_count": self._measure(slice_text),
            })

        return chunks
