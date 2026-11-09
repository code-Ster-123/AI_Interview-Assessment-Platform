import io
import logging
from typing import List, Dict, Any

logger = logging.getLogger("pdf-service")

try:
    import fitz  # PyMuPDF
    FITZ_AVAILABLE = True
except ImportError:
    fitz = None
    FITZ_AVAILABLE = False


class PDFExtractionError(Exception):
    """Custom exception raised when PDF extraction fails or document is unsupported."""
    pass


def extract_pdf_pages(file_bytes: bytes) -> List[Dict[str, Any]]:
    """
    Extracts text page by page from digital PDF bytes using PyMuPDF (fitz).
    Preserves 1-indexed page numbers for evidence grounding.
    Detects scanned or image-only PDFs with insufficient extractable text.
    
    Returns:
        List of dicts: [{"page_number": int, "text": str, "char_count": int}]
    """
    if not file_bytes or len(file_bytes) == 0:
        raise PDFExtractionError("The uploaded PDF file is empty (0 bytes). Please upload a valid PDF document.")

    if not FITZ_AVAILABLE:
        # Check if PyMuPDF is installed
        raise PDFExtractionError(
            "PyMuPDF ('fitz') is not installed in the environment. "
            "Please install it with: pip install pymupdf"
        )

    try:
        doc = fitz.open(stream=file_bytes, filetype="pdf")
    except Exception as e:
        logger.error(f"Failed to open PDF stream with fitz: {e}")
        raise PDFExtractionError(f"Malformed or corrupted PDF file. Could not parse document structure ({str(e)}).")

    if doc.page_count == 0:
        doc.close()
        raise PDFExtractionError("The uploaded PDF has 0 pages.")

    pages_data = []
    total_characters = 0

    for page_idx in range(doc.page_count):
        page_num = page_idx + 1
        try:
            page = doc.load_page(page_idx)
            text = page.get_text("text").strip()
            char_count = len(text)
            total_characters += char_count

            pages_data.append({
                "page_number": page_num,
                "text": text,
                "char_count": char_count,
            })
        except Exception as pe:
            logger.warning(f"Error extracting text from page {page_num}: {pe}")
            pages_data.append({
                "page_number": page_num,
                "text": "",
                "char_count": 0,
            })

    doc.close()

    # Detect scanned or image-only PDFs
    # If the total extractable text across all pages is under 50 characters, it's either an image scan or blank
    if total_characters < 50:
        raise PDFExtractionError(
            "Scanned or image-only PDF detected with insufficient extractable text "
            f"({total_characters} characters found). "
            "Please upload a digital PDF resume with selectable text."
        )

    logger.info(
        f"Successfully extracted {len(pages_data)} page(s) with {total_characters} characters from PDF."
    )
    return pages_data
