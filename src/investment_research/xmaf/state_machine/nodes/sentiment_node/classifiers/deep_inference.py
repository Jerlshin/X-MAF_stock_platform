import os
import json
import logging
import requests
from typing import List, Dict, Any

from investment_research.xmaf.connectors.schemas import IngestedSignal

logger = logging.getLogger(__name__)

class DeepInferenceEngine:
    """
    Tier 2 Engine: Takes high-signal payloads filtered by the Triage Shield
    and passes them to an LLM to extract a nuanced sentiment score, confidence 
    metric, and human-readable causal drivers.
    """
    def __init__(self):
        # Defaults to a local Ollama instance for free, private inference.
        # Can easily be swapped to Groq or HuggingFace via .env variables.
        self.api_url = os.getenv("SENTIMENT_LLM_URL", "http://localhost:11434/api/generate")
        self.model_name = os.getenv("SENTIMENT_LLM_MODEL", "qwen2.5:7b") # Updated to match your installed models
        
        # Determine if we're using Ollama based on the default URL
        self.is_ollama = "localhost:11434" in self.api_url

    def evaluate_signals(self, filtered_payloads: List[IngestedSignal]) -> Dict[str, Any]:
        """
        Aggregates high-signal items, prompts the LLM, and parses the structured JSON response.
        """
        # Default empty response if no high-signal data made it past the triage shield
        if not filtered_payloads:
            return {
                "score": 0.0, 
                "confidence": 0.0, 
                "drivers": ["No high-signal data found in the lookback window."]
            }

        # 1. Construct the context from the payloads
        compiled_text = "\n".join([
            f"- Source ({p.source_name}) | Headline: {p.title or ''} | Snippet: {p.body[:300]}"
            for p in filtered_payloads
        ])
        
        # 2. Build the strict structured prompt
        prompt = f"""
        You are an elite quantitative equity research analyst. Analyze the following news/social items for systematic market sentiment impacts.
        
        Context Stream:
        {compiled_text}
        
        Evaluate the overall sentiment of this context stream.
        Output EXACTLY in this JSON format without markdown wrapping, without backticks, and without additional text:
        {{
            "score": <float between -1.0 (highly bearish) and 1.0 (highly bullish)>,
            "confidence": <float between 0.0 and 1.0 based on clarity of the information>,
            "key_drivers": ["bullet point 1 explaining the score", "bullet point 2 explaining the score"]
        }}
        """
        
        # 3. Execute the API Call
        try:
            payload = {
                "model": self.model_name, 
                "prompt": prompt, 
                "stream": False,
                "format": "json" # Forces Ollama to strictly output valid JSON
            }
            
            # If using OpenAI/Groq compatible endpoints instead of Ollama, format appropriately
            if not self.is_ollama:
                headers = {"Authorization": f"Bearer {os.getenv('LLM_API_KEY')}", "Content-Type": "application/json"}
                payload = {
                    "model": self.model_name,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"}
                }
                response = requests.post(self.api_url, json=payload, headers=headers, timeout=45)
                response.raise_for_status()
                response_text = response.json()["choices"][0]["message"]["content"]
            else:
                response = requests.post(self.api_url, json=payload, timeout=45)
                
                # Catch 404 explicitly to give a helpful model missing error
                if response.status_code == 404:
                    error_msg = response.json().get("error", "Unknown 404 error")
                    logger.error(f"Ollama Error: {error_msg}. Model '{self.model_name}' might not be pulled.")
                    return {
                        "score": 0.0, 
                        "confidence": 0.0, 
                        "drivers": [f"Ollama Error: {error_msg}"]
                    }
                    
                response.raise_for_status()
                response_text = response.json().get("response", "")

            # 4. Clean and Parse the JSON output
            return self._parse_json_response(response_text)

        except Exception as e:
            logger.error(f"Deep inference execution failed: {e}")
            return {
                "score": 0.0, 
                "confidence": 0.0, 
                "drivers": [f"Deep inference execution failed: {str(e)}"]
            }

    def _parse_json_response(self, text: str) -> Dict[str, Any]:
        """Safely parses the LLM output, stripping markdown formatting if the model disobeys."""
        try:
            # Strip markdown code blocks if the model wrapped the JSON
            clean_text = text.strip()
            if clean_text.startswith("```json"):
                clean_text = clean_text[7:]
            if clean_text.startswith("```"):
                clean_text = clean_text[3:]
            if clean_text.endswith("```"):
                clean_text = clean_text[:-3]
                
            data = json.loads(clean_text.strip())
            
            return {
                "score": float(data.get("score", 0.0)),
                "confidence": float(data.get("confidence", 0.0)),
                "drivers": data.get("key_drivers", ["No drivers provided."])
            }
        except json.JSONDecodeError:
            logger.error(f"Failed to decode JSON from LLM response: {text}")
            return {
                "score": 0.0, 
                "confidence": 0.0, 
                "drivers": ["Failed to parse JSON response from inference engine."]
            }