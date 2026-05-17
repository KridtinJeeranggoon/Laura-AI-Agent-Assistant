"""
Laura RAG Engine - Production Grade
Vector DB สำหรับค้นหาเอกสาร
"""

import os
import logging
from dotenv import load_dotenv

from langchain_community.document_loaders import PyPDFDirectoryLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.vectorstores import FAISS
from langchain_huggingface import HuggingFaceEmbeddings

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

os.makedirs("documents", exist_ok=True)

VECTOR_DB_PATH = "faiss_index"
EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

def _get_embeddings():
    return HuggingFaceEmbeddings(
        model_name=EMBED_MODEL,
        model_kwargs={"device": "cpu"},
        encode_kwargs={"normalize_embeddings": True}
    )

def build_vector_db():
    logger.info("[RAG] Building vector database...")
    loader = PyPDFDirectoryLoader("documents")
    docs = loader.load()

    if not docs:
        logger.warning("[RAG] No PDF files found in 'documents/'")
        return False

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=800,
        chunk_overlap=150,
        separators=["\n\n", "\n", "。", ".", " ", ""]
    )
    splits = splitter.split_documents(docs)
    logger.info(f"[RAG] Split into {len(splits)} chunks from {len(docs)} pages")

    embeddings = _get_embeddings()
    vectorstore = FAISS.from_documents(documents=splits, embedding=embeddings)
    vectorstore.save_local(VECTOR_DB_PATH)
    logger.info("[RAG] Vector DB built and saved ✅")
    return True

def search_knowledge_base(query: str) -> str:
    """
    ใช้ Tool นี้เมื่อถามข้อมูลจากเอกสาร, คู่มือ, รายงาน, หรือข้อมูลที่อยู่ในไฟล์ที่ส่งมา
    query: คำค้นหาหรือคำถาม
    """
    logger.info(f"[RAG] Searching: {query}")

    if not os.path.exists(VECTOR_DB_PATH):
        return (
            "ยังไม่มีฐานข้อมูลเอกสารค่ะ "
            "ลอง PDF ส่งไฟล์มาให้ลอร่าอ่านก่อนได้เลยค่ะ"
        )

    try:
        embeddings = _get_embeddings()
        vectorstore = FAISS.load_local(
            VECTOR_DB_PATH, embeddings, allow_dangerous_deserialization=True
        )
        results = vectorstore.similarity_search_with_score(query, k=4)

        if not results:
            return "ไม่พบข้อมูลที่เกี่ยวข้องในเอกสารค่ะ"

        # กรองเฉพาะผลที่ score ดีพอ (ยิ่งน้อยยิ่งดีสำหรับ FAISS L2)
        good_results = [(doc, score) for doc, score in results if score < 1.5]
        if not good_results:
            return "ไม่พบข้อมูลที่ตรงกันมากพอในเอกสารค่ะ ลองถามด้วยคำอื่นได้นะคะ"

        context = "\n\n---\n\n".join([doc.page_content for doc, _ in good_results])
        return (
            f"ข้อมูลที่ค้นพบจากเอกสาร:\n{context}\n\n"
            "คำสั่ง: นำข้อมูลนี้ไปตอบคุณเคแบบกระชับ เข้าใจง่าย ไม่ต้องอ้างอิงแหล่งที่มา"
        )
    except Exception as e:
        logger.error(f"[RAG] Search error: {e}")
        return f"เกิดปัญหาตอนค้นหาค่ะ ({e})"

if __name__ == "__main__":
    build_vector_db()