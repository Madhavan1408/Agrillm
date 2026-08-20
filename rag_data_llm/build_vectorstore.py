"""
build_vectorstore.py
────────────────────
Builds the Agrithm FAISS vector store from data.txt.

Run this ONCE on your laptop to regenerate index.faiss + index.pkl.
Then copy those two files into:   utils/faiss_index/

Usage:
    python build_vectorstore.py
    python build_vectorstore.py --input /path/to/data.txt
    python build_vectorstore.py --input data.txt --output ./my_index

Requirements (install once):
    pip install faiss-cpu langchain-community langchain-huggingface sentence-transformers
"""

import os
import re
import sys
import time
import argparse
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

EMBED_MODEL   = os.environ.get("EMBED_MODEL", "sentence-transformers/LaBSE")
CHUNK_SIZE    = 500
CHUNK_OVERLAP = 80
MIN_CHUNK_LEN = 80

_BOILERPLATE = re.compile(
    r"(Home\s*\|.*?(Contact|Rights Reserved)"
    r"|©.*?All Rights Reserved"
    r"|Farmer'?s Handbook on Basic Agriculture\s*$"
    r"|© 2015 TNAU.*"
    r"|TNAU 2008.*All Rights Reserved"
    r"|Updated on \w+ \d{4})",
    re.IGNORECASE,
)

_CATEGORY_RULES = [
    ("plant_protection", re.compile(r"pest|insect|disease|fungus|blight|wilt|mite|aphid|thrip|spray|neem|fungicid|bacterio|virus|pathogen", re.I)),
    ("soil_nutrition",   re.compile(r"fertilizer|fertiliser|nutrition|npk|urea|phospho|potash|deficien|soil|organic|compost|manure|fym|micro.?nutri", re.I)),
    ("irrigation",       re.compile(r"irrigation|drip|sprinkler|flood.irri|water.stress|moisture|furrow|channel", re.I)),
    ("harvest_market",   re.compile(r"harvest|yield|market|price|mandi|grade|post.harvest|storage|packag|transport|export", re.I)),
    ("sowing_nursery",   re.compile(r"seed|sow|nursery|transplant|spacing|season|germina|seedling|dibbl|planting", re.I)),
    ("crop_variety",     re.compile(r"variet|hybrid|cultivar|genotype|breed|selection|improved.variet", re.I)),
    ("farm_management",  re.compile(r"farm.manage|cropping.system|intercrop|relay|mixed.crop|rotation|mechaniz|tractor|implement", re.I)),
    ("general_agri",     re.compile(r"agricult|farmer|field|crop|cultivation|production|income|extension|technology", re.I)),
]

def tag_category(text):
    for category, pattern in _CATEGORY_RULES:
        if pattern.search(text):
            return category
    return "general"

def clean_text(raw):
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    cleaned_lines = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            cleaned_lines.append("")
            continue
        if _BOILERPLATE.search(line):
            continue
        if re.fullmatch(r"[\w\s]{1,20}", line) and len(line.split()) <= 2:
            continue
        line = re.sub(r"[Â\x80-\x9f\xa0]", " ", line)
        line = re.sub(r"\s{3,}", "  ", line)
        cleaned_lines.append(line)
    result = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines))
    return result.strip()

def deduplicate_chunks(chunks):
    seen = set()
    clean = []
    for chunk in chunks:
        key = re.sub(r"\s+", " ", chunk.page_content).strip().lower()
        if key in seen:
            continue
        seen.add(key)
        clean.append(chunk)
    return clean

def build_chunks(text):
    try:
        from langchain_text_splitters import RecursiveCharacterTextSplitter
    except ImportError:
        from langchain.text_splitter import RecursiveCharacterTextSplitter
    from langchain_core.documents import Document
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        separators=["\n\n", "\n", ". ", " ", ""],
    )
    raw_chunks = splitter.split_text(text)
    log.info("Splitter produced %d raw chunks", len(raw_chunks))
    documents = []
    for i, chunk in enumerate(raw_chunks):
        chunk = chunk.strip()
        if len(chunk) < MIN_CHUNK_LEN:
            continue
        documents.append(Document(
            page_content=chunk,
            metadata={"source": "data.txt", "category": tag_category(chunk), "chunk_id": i},
        ))
    return documents

def build(input_path, output_dir):
    log.info("=" * 55)
    log.info("Agrithm FAISS Vector Store Builder")
    log.info("=" * 55)
    log.info("Input  : %s", input_path)
    log.info("Output : %s", output_dir)
    log.info("Model  : %s", EMBED_MODEL)

    log.info("Step 1/5 — Reading %s ...", input_path)
    with open(input_path, "r", encoding="utf-8", errors="ignore") as f:
        raw = f.read()
    log.info("  Read %d chars, %d lines", len(raw), raw.count("\n"))

    log.info("Step 2/5 — Cleaning text ...")
    cleaned = clean_text(raw)
    log.info("  After cleaning: %d chars (removed %d chars of noise)", len(cleaned), len(raw) - len(cleaned))

    log.info("Step 3/5 — Chunking (size=%d, overlap=%d) ...", CHUNK_SIZE, CHUNK_OVERLAP)
    docs = build_chunks(cleaned)
    log.info("  %d chunks before deduplication", len(docs))
    docs = deduplicate_chunks(docs)
    log.info("  %d chunks after deduplication", len(docs))

    from collections import Counter
    cat_counts = Counter(d.metadata["category"] for d in docs)
    log.info("  Category breakdown:")
    for cat, cnt in cat_counts.most_common():
        log.info("    %-25s : %d chunks", cat, cnt)

    log.info("Step 4/5 — Loading embedding model: %s", EMBED_MODEL)
    log.info("  (First run downloads ~900MB — subsequent runs use local cache)")
    t0 = time.time()
    try:
        from langchain_huggingface import HuggingFaceEmbeddings
    except ImportError:
        log.error("Missing: pip install langchain-huggingface sentence-transformers")
        sys.exit(1)
    embeddings = HuggingFaceEmbeddings(
        model_name=EMBED_MODEL,
        encode_kwargs={"normalize_embeddings": True, "batch_size": 64},
    )
    log.info("  Model loaded in %.1fs", time.time() - t0)

    log.info("Step 5/5 — Building FAISS index for %d chunks ...", len(docs))
    log.info("  This embeds all chunks — may take 2-10 min on CPU")
    t0 = time.time()
    try:
        from langchain_community.vectorstores import FAISS
    except ImportError:
        log.error("Missing: pip install langchain-community faiss-cpu")
        sys.exit(1)

    BATCH = 200
    all_texts    = [d.page_content for d in docs]
    all_metadata = [d.metadata     for d in docs]
    vectorstore  = None

    for start in range(0, len(all_texts), BATCH):
        end = min(start + BATCH, len(all_texts))
        if vectorstore is None:
            vectorstore = FAISS.from_texts(
                texts=all_texts[start:end],
                embedding=embeddings,
                metadatas=all_metadata[start:end],
            )
        else:
            vectorstore.add_texts(
                texts=all_texts[start:end],
                metadatas=all_metadata[start:end],
            )
        pct = int(end / len(all_texts) * 100)
        log.info("  Embedded %d/%d chunks (%d%%)", end, len(all_texts), pct)

    log.info("  Indexing complete in %.1fs", time.time() - t0)

    os.makedirs(output_dir, exist_ok=True)
    vectorstore.save_local(output_dir)

    faiss_size = os.path.getsize(os.path.join(output_dir, "index.faiss")) / 1024 / 1024
    pkl_size   = os.path.getsize(os.path.join(output_dir, "index.pkl"))   / 1024 / 1024

    log.info("")
    log.info("=" * 55)
    log.info("Vector store saved!")
    log.info("  index.faiss : %.2f MB", faiss_size)
    log.info("  index.pkl   : %.2f MB", pkl_size)
    log.info("  Total chunks: %d", len(docs))
    log.info("  Total vectors: %d", vectorstore.index.ntotal)
    log.info("=" * 55)
    log.info("")
    log.info("Copy both files to:  utils/faiss_index/")
    log.info("Then verify with:    python utils/rag.py")

def smoke_test(output_dir):
    log.info("Running smoke test ...")
    try:
        from langchain_huggingface import HuggingFaceEmbeddings
        from langchain_community.vectorstores import FAISS
        embeddings = HuggingFaceEmbeddings(
            model_name=EMBED_MODEL,
            encode_kwargs={"normalize_embeddings": True},
        )
        store = FAISS.load_local(
            folder_path=output_dir,
            embeddings=embeddings,
            allow_dangerous_deserialization=True,
        )
        results = store.similarity_search_with_score("yellow leaves wheat nutrient deficiency", k=3)
        log.info("Smoke test PASSED — top 3 results:")
        for i, (doc, score) in enumerate(results, 1):
            sim = max(0.0, 1.0 - score / 2.0)
            log.info("  [%d] sim=%.3f | %-20s | %s...",
                     i, sim, doc.metadata.get("category","?"),
                     doc.page_content[:80].replace("\n"," "))
    except Exception as exc:
        log.error("Smoke test failed: %s", exc)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build Agrithm FAISS vector store from data.txt")
    parser.add_argument("--input",  "-i", default="data.txt",
                        help="Path to data.txt  (default: ./data.txt)")
    parser.add_argument("--output", "-o", default=os.path.join("utils","faiss_index"),
                        help="Output dir for index files  (default: utils/faiss_index/)")
    parser.add_argument("--no-smoke-test", action="store_true",
                        help="Skip smoke test after building")
    args = parser.parse_args()

    if not os.path.isfile(args.input):
        log.error("Input file not found: %s", args.input)
        log.error("Put data.txt in the same folder or pass --input /full/path/to/data.txt")
        sys.exit(1)

    build(args.input, args.output)
    if not args.no_smoke_test:
        smoke_test(args.output)