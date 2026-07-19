import re
from typing import List

class TranscriptParser:
    """
    Utilities for ingesting and chunking raw corporate transcripts.
    This prevents memory overload when scanning massive 10,000-word documents.
    """
    
    @staticmethod
    def clean_text(text: str) -> str:
        """Removes excessive whitespace, newlines, and non-printable characters."""
        text = re.sub(r'\s+', ' ', text)
        text = re.sub(r'\[.*?\]', '', text) # Remove bracketed text like [Operator Instructions]
        return text.strip()

    @staticmethod
    def split_into_sentences(text: str) -> List[str]:
        """Splits a large transcript body into processable sentence arrays."""
        # Simple regex for sentence splitting (handles basic punctuation)
        sentences = re.split(r'(?<=[.!?])\s+', TranscriptParser.clean_text(text))
        return [s for s in sentences if len(s) > 10]

    @staticmethod
    def extract_executive_remarks(text: str) -> str:
        """
        Attempt to isolate the 'Prepared Remarks' or 'Management Discussion' 
        from the 'Q&A' section if standard headings exist.
        """
        qa_markers = [
            "question-and-answer session", 
            "question and answer session",
            "q&a",
            "operator, please open the line"
        ]
        
        lower_text = text.lower()
        earliest_qa_index = len(text)
        
        for marker in qa_markers:
            idx = lower_text.find(marker)
            if idx != -1 and idx < earliest_qa_index:
                earliest_qa_index = idx
                
        if earliest_qa_index < len(text):
            # Return the text before the Q&A starts
            return text[:earliest_qa_index]
            
        return text # If no marker found, return the whole text