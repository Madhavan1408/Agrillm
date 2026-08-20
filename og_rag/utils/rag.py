# """
# utils/rag.py
# ────────────
# RAG pipeline for Agrithm — local FAISS backend (no Supabase needed).

# Architecture:
#   User query (English, translated by bot.py)
#       │
#       ▼
#   Embed query  ──→  HuggingFaceEmbeddings (LaBSE, 768-dim)
#       │
#       ▼
#   FAISS similarity_search_with_score()
#       │  (cosine similarity, local index.faiss + index.pkl)
#       ▼
#   Top-K relevant chunks returned to bot.py
#       │
#       ▼
#   bot.py builds full prompt:
#       [Farmer Profile] + [Language Instruction] + [Chunks] + [Question]
#       │
#       ▼
#   bot.py calls Ollama  (dhenu2-farming:latest)
#       │
#       ▼
#   Response translated + sent to farmer

# HOW TO USE:
#   1. Copy index.faiss and index.pkl into the path set by FAISS_INDEX_DIR
#      (default: same folder as this file, i.e. utils/)
#   2. Set FAISS_INDEX_DIR in your .env if you want a custom path:
#          FAISS_INDEX_DIR=/home/yourname/agrithm/faiss_index
#   3. Install dependencies:
#          pip install faiss-cpu langchain-community langchain-huggingface sentence-transformers

# NOTE:
#   This file does NOT call Ollama.
#   It only embeds the query and searches the local FAISS index.
#   All LLM calls are handled by bot.py so farmer profile, language,
#   and system prompt are applied correctly in one place.
# """

# import os
# import sys
# import logging

# sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# from agrithm_config import (
#     EMBED_MODEL,
#     TOP_K,
#     MIN_SIMILARITY,
# )

# log = logging.getLogger(__name__)

# # ── FAISS index location ──────────────────────────────────────────
# # Hardcoded to your local vector store folder.
# # To use a different path, set FAISS_INDEX_DIR in your .env instead:
# #     FAISS_INDEX_DIR=D:\agribot\og_rag\vector_store
# _THIS_DIR       = os.path.dirname(os.path.abspath(__file__))
# FAISS_INDEX_DIR = os.environ.get(
#     "FAISS_INDEX_DIR",
#     r"D:\agribot\og_rag\vector_store",  # ← your FAISS index folder
# ).strip()

# # ── Lazy-loaded models and index ─────────────────────────────────
# _embeddings  = None
# _faiss_store = None
# _init_failed = False


# def _init() -> bool:
#     """
#     Lazy-load the LaBSE embedding model and FAISS index on first call.
#     Returns True if ready, False if something failed.

#     Expected files inside FAISS_INDEX_DIR:
#         index.faiss   — the FAISS binary index
#         index.pkl     — the LangChain InMemoryDocstore + index_to_docstore_id map
#     """
#     global _embeddings, _faiss_store, _init_failed

#     if _faiss_store is not None:
#         return True
#     if _init_failed:
#         return False

#     # ── Check index files exist ───────────────────────────────────
#     faiss_file = os.path.join(FAISS_INDEX_DIR, "index.faiss")
#     pkl_file   = os.path.join(FAISS_INDEX_DIR, "index.pkl")

#     if not os.path.isfile(faiss_file) or not os.path.isfile(pkl_file):
#         log.error(
#             "[RAG] FAISS index files not found in: %s\n"
#             "      Expected: index.faiss and index.pkl\n"
#             "      Set FAISS_INDEX_DIR in your .env to point at the right folder.",
#             FAISS_INDEX_DIR,
#         )
#         _init_failed = True
#         return False

#     # ── Load embedding model ──────────────────────────────────────
#     try:
#         log.info("[RAG] Loading embedding model: %s", EMBED_MODEL)
#         from langchain_huggingface import HuggingFaceEmbeddings
#         _embeddings = HuggingFaceEmbeddings(
#             model_name=EMBED_MODEL,
#             encode_kwargs={"normalize_embeddings": True, "batch_size": 32},
#         )
#         log.info("[RAG] Embedding model ready.")
#     except ImportError:
#         log.error(
#             "[RAG] langchain_huggingface not installed.\n"
#             "      Run: pip install langchain-huggingface sentence-transformers"
#         )
#         _init_failed = True
#         return False
#     except Exception as exc:
#         log.error("[RAG] Embedding model init failed: %s", exc)
#         _init_failed = True
#         return False

#     # ── Load FAISS index ──────────────────────────────────────────
#     try:
#         log.info("[RAG] Loading FAISS index from: %s", FAISS_INDEX_DIR)
#         from langchain_community.vectorstores import FAISS
#         _faiss_store = FAISS.load_local(
#             folder_path=FAISS_INDEX_DIR,
#             embeddings=_embeddings,
#             allow_dangerous_deserialization=True,   # safe — your own index file
#         )
#         log.info(
#             "[RAG] FAISS index ready | vectors: %d | index dir: %s",
#             _faiss_store.index.ntotal,
#             FAISS_INDEX_DIR,
#         )
#         return True
#     except ImportError:
#         log.error(
#             "[RAG] langchain_community not installed.\n"
#             "      Run: pip install langchain-community faiss-cpu"
#         )
#         _init_failed = True
#         return False
#     except Exception as exc:
#         log.error("[RAG] FAISS index load failed: %s", exc)
#         _init_failed = True
#         return False


# # ── Main RAG function (chunks only — NO Ollama call) ─────────────
# def get_relevant_chunks(english_query: str) -> dict:
#     """
#     Embeds the English query and retrieves the most relevant chunks
#     from the local FAISS index. Does NOT call Ollama.

#     Args:
#         english_query: Farmer's question already translated to English.

#     Returns:
#         {
#             "chunks":      list[{"topic": str, "content": str, "source": str}],
#             "chunks_used": int,
#             "context_str": str,   # pre-formatted, ready to inject into prompt
#             "fallback":    bool,  # True = no chunks found or error occurred
#             "error":       str | None,
#         }

#     The caller (bot.py) uses context_str directly in the prompt:
#         prompt = f"{farmer_ctx}\\n{result['context_str']}\\nFarmer says: {description}"
#     """

#     def _empty(err=None):
#         return {
#             "chunks":      [],
#             "chunks_used": 0,
#             "context_str": "",
#             "fallback":    True,
#             "error":       err,
#         }

#     # ── 1. Init embedding model + FAISS index ─────────────────────
#     if not _init():
#         return _empty("FAISS index or embedding model not available")

#     # ── 2. Similarity search (returns (Document, score) pairs) ────
#     # FAISS with cosine similarity: score is L2 distance on normalised vectors.
#     # Lower score = more similar. We convert to a 0-1 similarity below.
#     try:
#         log.info("[RAG] Searching FAISS for: %s", english_query[:80])
#         results = _faiss_store.similarity_search_with_score(
#             query=english_query,
#             k=TOP_K,
#         )
#     except Exception as exc:
#         log.error("[RAG] FAISS search failed: %s", exc)
#         return _empty(f"FAISS search failed: {exc}")

#     if not results:
#         log.warning("[RAG] No chunks found for: %s", english_query[:80])
#         return _empty("No relevant chunks found")

#     # ── 3. Filter by similarity threshold and format ──────────────
#     chunks = []
#     parts  = ["--- Relevant knowledge from Agrithm database ---"]

#     for i, (doc, raw_score) in enumerate(results, 1):
#         # Convert L2 distance on unit vectors → cosine similarity
#         # similarity = 1 - (raw_score / 2)  for normalised embeddings
#         similarity = max(0.0, 1.0 - float(raw_score) / 2.0)

#         if similarity < MIN_SIMILARITY:
#             log.debug(
#                 "[RAG] Chunk %d dropped (similarity %.3f < threshold %.2f)",
#                 i, similarity, MIN_SIMILARITY,
#             )
#             continue

#         content = (doc.page_content or "").strip()
#         if not content:
#             continue

#         meta     = doc.metadata or {}
#         source   = meta.get("source")   or meta.get("source_file") or "knowledge base"
#         category = meta.get("category") or meta.get("topic")       or "general"

#         chunks.append({
#             "topic":   category,
#             "content": content,
#             "source":  source,
#         })

#         parts.append(
#             f"[{len(chunks)}] Category: {category} | Source: {source} "
#             f"| Relevance: {similarity:.2f}\n{content}"
#         )

#     if not chunks:
#         log.warning(
#             "[RAG] All %d chunks below similarity threshold %.2f",
#             len(results), MIN_SIMILARITY,
#         )
#         return _empty("No chunks met the similarity threshold")

#     parts.append("--- End of knowledge context ---")
#     context_str = "\n\n".join(parts)

#     log.info(
#         "[RAG] Built context: %d/%d chunks kept | %d chars | sources: %s",
#         len(chunks),
#         len(results),
#         len(context_str),
#         list({c["source"] for c in chunks}),
#     )

#     return {
#         "chunks":      chunks,
#         "chunks_used": len(chunks),
#         "context_str": context_str,
#         "fallback":    False,
#         "error":       None,
#     }


# # ── Backward-compatible alias so old bot.py imports still work ────
# def query_agrithm(english_query: str) -> dict:
#     """
#     Backward-compatible wrapper around get_relevant_chunks().
#     Returns the same shape as the old Supabase version.
#     """
#     result = get_relevant_chunks(english_query)
#     return {
#         "answer":      result["context_str"],
#         "sources":     [c["source"] for c in result["chunks"]],
#         "chunks_used": result["chunks_used"],
#         "fallback":    result["fallback"],
#     }


# # ── Daily digest helper ───────────────────────────────────────────
# def get_digest_chunks(district: str, crop: str) -> dict:
#     """
#     Fetches relevant chunks for the morning digest.
#     bot.py calls this and builds the digest prompt with farmer context.
#     """
#     query = (
#         f"Latest agricultural advisories, weather alerts, pest warnings, "
#         f"and government schemes for {crop} farmers in {district} district India"
#     )
#     return get_relevant_chunks(query)


# # ── Quick smoke-test (run this file directly to verify setup) ─────
# if __name__ == "__main__":
#     logging.basicConfig(
#         level=logging.INFO,
#         format="%(levelname)s | %(message)s",
#     )
#     print("\n=== Agrithm FAISS RAG — smoke test ===\n")
#     print(f"Index dir : {FAISS_INDEX_DIR}")
#     print(f"Embed model: {EMBED_MODEL}")
#     print(f"Top-K      : {TOP_K}")
#     print(f"Min sim    : {MIN_SIMILARITY}\n")

#     test_query = "yellow leaves on wheat crop in Punjab"
#     print(f"Test query : {test_query}\n")

#     result = get_relevant_chunks(test_query)

#     if result["fallback"]:
#         print(f"FALLBACK — error: {result['error']}")
#     else:
#         print(f"Chunks found : {result['chunks_used']}")
#         print(f"Context chars: {len(result['context_str'])}")
#         print("\n--- Context preview (first 500 chars) ---")
#         print(result["context_str"][:500])
#         print("...")

"""
utils/rag.py
────────────
RAG pipeline for Agrithm — local FAISS backend (no Supabase needed).

Architecture:
  User query (English, translated by bot.py)
      │
      ▼
  Embed query  ──→  HuggingFaceEmbeddings (paraphrase-multilingual-MiniLM-L12-v2, 384-dim)
      │
      ▼
  FAISS similarity_search_with_score()
      │  (cosine similarity, local index.faiss + index.pkl)
      ▼
  Top-K relevant chunks returned to bot.py
      │
      ▼
  bot.py builds full prompt:
      [Farmer Profile] + [Language Instruction] + [Chunks] + [Question]
      │
      ▼
  bot.py calls Ollama  (dhenu2-farming:latest)
      │
      ▼
  Response translated + sent to farmer

HOW TO USE:
  1. Copy index.faiss and index.pkl into the path set by FAISS_INDEX_DIR
     (default: same folder as this file, i.e. utils/)
  2. Set FAISS_INDEX_DIR in your .env if you want a custom path:
         FAISS_INDEX_DIR=/home/yourname/agrithm/faiss_index
  3. Install dependencies:
         pip install faiss-cpu langchain-community langchain-huggingface sentence-transformers

IMPORTANT — EMBED MODEL MUST MATCH YOUR VECTOR STORE:
  Your index was built with: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
  Make sure agrithm_config.py has:
      EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

NOTE:
  This file does NOT call Ollama.
  It only embeds the query and searches the local FAISS index.
  All LLM calls are handled by bot.py so farmer profile, language,
  and system prompt are applied correctly in one place.
"""

import os
import sys
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agrithm_config import (
    EMBED_MODEL,
    TOP_K,
    MIN_SIMILARITY,
)

log = logging.getLogger(__name__)

# ── FAISS index location ──────────────────────────────────────────
# Hardcoded to your local vector store folder.
# To use a different path, set FAISS_INDEX_DIR in your .env instead:
#     FAISS_INDEX_DIR=D:\agribot\og_rag\vector_store
_THIS_DIR       = os.path.dirname(os.path.abspath(__file__))
FAISS_INDEX_DIR = os.environ.get(
    "FAISS_INDEX_DIR",
    r"D:\agribot\og_rag\vector_store",  # ← your FAISS index folder
).strip()

# ── Lazy-loaded models and index ─────────────────────────────────
_embeddings  = None
_faiss_store = None
_init_failed = False


def _init() -> bool:
    """
    Lazy-load the LaBSE embedding model and FAISS index on first call.
    Returns True if ready, False if something failed.

    Expected files inside FAISS_INDEX_DIR:
        index.faiss   — the FAISS binary index
        index.pkl     — the LangChain InMemoryDocstore + index_to_docstore_id map
    """
    global _embeddings, _faiss_store, _init_failed

    if _faiss_store is not None:
        return True
    if _init_failed:
        return False

    # ── Check index files exist ───────────────────────────────────
    faiss_file = os.path.join(FAISS_INDEX_DIR, "index.faiss")
    pkl_file   = os.path.join(FAISS_INDEX_DIR, "index.pkl")

    if not os.path.isfile(faiss_file) or not os.path.isfile(pkl_file):
        log.error(
            "[RAG] FAISS index files not found in: %s\n"
            "      Expected: index.faiss and index.pkl\n"
            "      Set FAISS_INDEX_DIR in your .env to point at the right folder.",
            FAISS_INDEX_DIR,
        )
        _init_failed = True
        return False

    # ── Load embedding model ──────────────────────────────────────
    try:
        log.info("[RAG] Loading embedding model: %s", EMBED_MODEL)
        from langchain_huggingface import HuggingFaceEmbeddings
        _embeddings = HuggingFaceEmbeddings(
            model_name=EMBED_MODEL,
            encode_kwargs={"normalize_embeddings": True, "batch_size": 32},
        )
        log.info("[RAG] Embedding model ready.")
    except ImportError:
        log.error(
            "[RAG] langchain_huggingface not installed.\n"
            "      Run: pip install langchain-huggingface sentence-transformers"
        )
        _init_failed = True
        return False
    except Exception as exc:
        log.error("[RAG] Embedding model init failed: %s", exc)
        _init_failed = True
        return False

    # ── Load FAISS index ──────────────────────────────────────────
    try:
        log.info("[RAG] Loading FAISS index from: %s", FAISS_INDEX_DIR)
        from langchain_community.vectorstores import FAISS
        _faiss_store = FAISS.load_local(
            folder_path=FAISS_INDEX_DIR,
            embeddings=_embeddings,
            allow_dangerous_deserialization=True,   # safe — your own index file
        )

        # ── Dimension sanity check ────────────────────────────────
        # Catches the silent crash that happens when EMBED_MODEL dim
        # doesn't match what the index was built with.
        index_dim  = _faiss_store.index.d
        test_vec   = _embeddings.embed_query("test")
        model_dim  = len(test_vec)
        if index_dim != model_dim:
            log.error(
                "[RAG] DIMENSION MISMATCH — index expects %d-dim vectors "
                "but model '%s' produces %d-dim vectors.\n"
                "      Fix: update EMBED_MODEL in agrithm_config.py to match "
                "the model used when building the index.\n"
                "      Your index was likely built with: "
                "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 (384-dim)",
                index_dim, EMBED_MODEL, model_dim,
            )
            _init_failed = True
            return False

        log.info(
            "[RAG] FAISS index ready | vectors: %d | dim: %d | index dir: %s",
            _faiss_store.index.ntotal,
            index_dim,
            FAISS_INDEX_DIR,
        )
        return True
    except ImportError:
        log.error(
            "[RAG] langchain_community not installed.\n"
            "      Run: pip install langchain-community faiss-cpu"
        )
        _init_failed = True
        return False
    except Exception as exc:
        log.error("[RAG] FAISS index load failed: %s", exc)
        _init_failed = True
        return False


# ── Main RAG function (chunks only — NO Ollama call) ─────────────
def get_relevant_chunks(english_query: str) -> dict:
    """
    Embeds the English query and retrieves the most relevant chunks
    from the local FAISS index. Does NOT call Ollama.

    Args:
        english_query: Farmer's question already translated to English.

    Returns:
        {
            "chunks":      list[{"topic": str, "content": str, "source": str}],
            "chunks_used": int,
            "context_str": str,   # pre-formatted, ready to inject into prompt
            "fallback":    bool,  # True = no chunks found or error occurred
            "error":       str | None,
        }

    The caller (bot.py) uses context_str directly in the prompt:
        prompt = f"{farmer_ctx}\\n{result['context_str']}\\nFarmer says: {description}"
    """

    def _empty(err=None):
        return {
            "chunks":      [],
            "chunks_used": 0,
            "context_str": "",
            "fallback":    True,
            "error":       err,
        }

    # ── 1. Init embedding model + FAISS index ─────────────────────
    if not _init():
        return _empty("FAISS index or embedding model not available")

    # ── 2. Similarity search (returns (Document, score) pairs) ────
    # FAISS with cosine similarity: score is L2 distance on normalised vectors.
    # Lower score = more similar. We convert to a 0-1 similarity below.
    try:
        log.info("[RAG] Searching FAISS for: %s", english_query[:80])
        results = _faiss_store.similarity_search_with_score(
            query=english_query,
            k=TOP_K,
        )
    except Exception as exc:
        log.error("[RAG] FAISS search failed: %s", exc)
        return _empty(f"FAISS search failed: {exc}")

    if not results:
        log.warning("[RAG] No chunks found for: %s", english_query[:80])
        return _empty("No relevant chunks found")

    # ── 3. Filter by similarity threshold and format ──────────────
    chunks = []
    parts  = ["--- Relevant knowledge from Agrithm database ---"]

    for i, (doc, raw_score) in enumerate(results, 1):
        # Convert L2 distance on unit vectors → cosine similarity
        # similarity = 1 - (raw_score / 2)  for normalised embeddings
        similarity = max(0.0, 1.0 - float(raw_score) / 2.0)

        if similarity < MIN_SIMILARITY:
            log.debug(
                "[RAG] Chunk %d dropped (similarity %.3f < threshold %.2f)",
                i, similarity, MIN_SIMILARITY,
            )
            continue

        content = (doc.page_content or "").strip()
        if not content:
            continue

        meta     = doc.metadata or {}
        source   = meta.get("source")   or meta.get("source_file") or "knowledge base"
        category = meta.get("category") or meta.get("topic")       or "general"

        chunks.append({
            "topic":   category,
            "content": content,
            "source":  source,
        })

        parts.append(
            f"[{len(chunks)}] Category: {category} | Source: {source} "
            f"| Relevance: {similarity:.2f}\n{content}"
        )

    if not chunks:
        log.warning(
            "[RAG] All %d chunks below similarity threshold %.2f",
            len(results), MIN_SIMILARITY,
        )
        return _empty("No chunks met the similarity threshold")

    parts.append("--- End of knowledge context ---")
    context_str = "\n\n".join(parts)

    log.info(
        "[RAG] Built context: %d/%d chunks kept | %d chars | sources: %s",
        len(chunks),
        len(results),
        len(context_str),
        list({c["source"] for c in chunks}),
    )

    return {
        "chunks":      chunks,
        "chunks_used": len(chunks),
        "context_str": context_str,
        "fallback":    False,
        "error":       None,
    }


# ── Backward-compatible alias so old bot.py imports still work ────
def query_agrithm(english_query: str) -> dict:
    """
    Backward-compatible wrapper around get_relevant_chunks().
    Returns the same shape as the old Supabase version.
    """
    result = get_relevant_chunks(english_query)
    return {
        "answer":      result["context_str"],
        "sources":     [c["source"] for c in result["chunks"]],
        "chunks_used": result["chunks_used"],
        "fallback":    result["fallback"],
    }


# ── Daily digest helper ───────────────────────────────────────────
def get_digest_chunks(district: str, crop: str) -> dict:
    """
    Fetches relevant chunks for the morning digest.
    bot.py calls this and builds the digest prompt with farmer context.
    """
    query = (
        f"Latest agricultural advisories, weather alerts, pest warnings, "
        f"and government schemes for {crop} farmers in {district} district India"
    )
    return get_relevant_chunks(query)


# ── Quick smoke-test (run this file directly to verify setup) ─────
if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s | %(message)s",
    )
    print("\n=== Agrithm FAISS RAG — smoke test ===\n")
    print(f"Index dir : {FAISS_INDEX_DIR}")
    print(f"Embed model: {EMBED_MODEL}")
    print(f"Top-K      : {TOP_K}")
    print(f"Min sim    : {MIN_SIMILARITY}\n")

    test_query = "yellow leaves on wheat crop in Punjab"
    print(f"Test query : {test_query}\n")

    result = get_relevant_chunks(test_query)

    if result["fallback"]:
        print(f"FALLBACK — error: {result['error']}")
    else:
        print(f"Chunks found : {result['chunks_used']}")
        print(f"Context chars: {len(result['context_str'])}")
        print("\n--- Context preview (first 500 chars) ---")
        print(result["context_str"][:500])
        print("...")