import os
import logging
from typing import Dict, Any, Optional
from azure.identity import DefaultAzureCredential
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeResult
from azure.core.credentials import AzureKeyCredential

class EnterpriseInvoiceEngine:
    def __init__(self):
        endpoint = os.environ["DOCUMENT_INTELLIGENCE_ENDPOINT"]
        api_key = os.getenv("DOCUMENT_INTELLIGENCE_KEY")
        
        # Authenticate via Key or Managed Identity Credential
        if api_key:
            self.client = DocumentIntelligenceClient(endpoint=endpoint, credential=AzureKeyCredential(api_key))
        else:
            self.client = DocumentIntelligenceClient(endpoint=endpoint, credential=DefaultAzureCredential())

    def _resolve_field_value(self, field: Any) -> Optional[Any]:
        """
        Safely extracts data using properties required by the azure-ai-documentintelligence SDK.
        Bypasses the generic, deprecated '.value' attribute to prevent AttributeErrors.
        """
        if not field:
            return None
        
        # Map Azure document field types to their corresponding concrete properties
        if field.type == "string":
            return field.value_string
        elif field.type == "date":
            return str(field.value_date) if field.value_date else None
        elif field.type == "currency":
            return field.value_currency.amount if field.value_currency else None
        elif field.type == "integer":
            return field.value_integer
        elif field.type == "number":
            return field.value_number
        elif field.type == "phoneNumber":
            return field.value_phone_number
        
        # Universal fallback option to capture the visual text token string directly
        return field.content

    def extract_invoice_fields(self, invoice_pdf_bytes: bytes) -> Dict[str, Any]:
        """
        Transmits raw binary arrays directly to the Document Intelligence endpoint 
        and maps fields dynamically based on runtime strongly-typed definitions.
        """
        logging.info("[OCR Engine] Submitting binary payload to prebuilt-invoice endpoint...")
        
        poller = self.client.begin_analyze_document(
            model_id="prebuilt-invoice", 
            analyze_request=invoice_pdf_bytes,  # Direct binary transmission prevents serialization failure
            content_type="application/pdf"
        )
        result: AnalyzeResult = poller.result()
        
        # Initialize uniform schema dictionary format
        extracted_data = {
            "vendor_name": None, 
            "invoice_id": None, 
            "invoice_date": None,
            "due_date": None, 
            "purchase_order": None, 
            "invoice_total": None,
            "total_tax": None, 
            "line_items": []
        }

        if not result.documents:
            logging.warning("[OCR Engine] No structured invoice schemas found in payload.")
            return extracted_data

        # Safely capture the extracted key-value structures from the first detected document
        fields = result.documents[0].fields
        if not fields:
            return extracted_data

        # 1. Map Header & Metadata Fields using the type-safe resolver
        extracted_data["vendor_name"] = self._resolve_field_value(fields.get("VendorName"))
        extracted_data["invoice_id"] = self._resolve_field_value(fields.get("InvoiceId"))
        extracted_data["invoice_date"] = self._resolve_field_value(fields.get("InvoiceDate"))
        extracted_data["due_date"] = self._resolve_field_value(fields.get("DueDate"))
        extracted_data["purchase_order"] = self._resolve_field_value(fields.get("PurchaseOrder"))
        extracted_data["invoice_total"] = self._resolve_field_value(fields.get("InvoiceTotal"))
        extracted_data["total_tax"] = self._resolve_field_value(fields.get("TotalTax"))

        # 2. Extract Line Items safely from nested arrays
        items_field = fields.get("Items")
        if items_field and items_field.type == "array" and items_field.value_array:
            logging.info(f"[OCR Engine] Parsing {len(items_field.value_array)} itemized lines found in document...")
            
            for item in items_field.value_array:
                # In modern SDK, array elements of objects are stored under value_object as dictionaries
                if item.type == "object" and item.value_object:
                    it_fields = item.value_object
                    
                    extracted_data["line_items"].append({
                        "description": self._resolve_field_value(it_fields.get("Description")),
                        "quantity": self._resolve_field_value(it_fields.get("Quantity")),
                        "unit_price": self._resolve_field_value(it_fields.get("UnitPrice")),
                        "amount": self._resolve_field_value(it_fields.get("Amount"))
                    })
                    
        return extracted_data
