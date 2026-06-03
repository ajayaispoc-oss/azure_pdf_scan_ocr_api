import azure.functions as func
import logging
import json
import os
import re
import datetime
from azure.storage.blob import BlobServiceClient
from invoice_engine import EnterpriseInvoiceEngine

app = func.FunctionApp()
invoice_processor = EnterpriseInvoiceEngine()

@app.blob_trigger(
    arg_name="myblob", 
    path="input-invoices/{name}.pdf",  # Monitored source container
    connection="ADLSGen2ConnectionString"
)
def adls_gen2_invoice_pipeline(myblob: func.InputStream):
    full_blob_path = myblob.name
    filename = full_blob_path.split('/')[-1]
    logging.info(f"[Pipeline Triggered] Ingesting file stream from container path: {full_blob_path}")

    conn_str = os.environ["ADLSGen2ConnectionString"]
    blob_service_client = BlobServiceClient.from_connection_string(conn_str)
    
    try:
        # Read the raw binary stream immediately from the input blob to prevent pointer exhaustion
        raw_pdf_bytes = myblob.read()
        if not raw_pdf_bytes or len(raw_pdf_bytes) == 0:
            raise ValueError("The incoming file resolved to an empty or invalid 0-byte stream.")

        # Execute direct Azure AI Document Intelligence Prebuilt OCR Pipeline
        logging.info(f"[OCR Job Process] Forwarding byte-stream for '{filename}' directly to Azure...")
        extracted_json_map = invoice_processor.extract_invoice_fields(raw_pdf_bytes)
        
        # Parse clean filename identifiers
        invoice_id = extracted_json_map.get("invoice_id")
        clean_id = re.sub(r'[^A-Za-z0-9_\-]', '', str(invoice_id)) if invoice_id else "EXTRACTED-INVOICE"
        
        # Build UTC timestamp filename
        timestamp = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        output_filename = f"extracted_json/{clean_id}_{timestamp}.json"
        
        # Map target client endpoint to 'invoice-processed' container
        output_client = blob_service_client.get_blob_client(
            container="invoice-processed", 
            blob=output_filename
        )
        
        # Serialize dictionary dataset into structured pretty JSON payload string
        json_payload = json.dumps(extracted_json_map, indent=4)
        
        # Direct data commit upload
        output_client.upload_blob(json_payload, overwrite=True)
        logging.info(f"[Success Commit] Structured JSON written directly to: invoice-processed/{output_filename}")
        
    except Exception as general_pipeline_error:
        error_msg = str(general_pipeline_error)
        logging.CRITICAL(f"[Pipeline Terminated] Global error handling payload '{filename}': {error_msg}")
        
        try:
            # Re-seek safety backup stream
            myblob.seek(0)
            backup_bytes = myblob.read()
            
            # Strip invalid carriage returns, tabs, and newlines to avoid HTTP storage header errors
            sanitized_reason = error_msg.replace('\n', ' ').replace('\r', ' ').replace('\t', ' ')
            sanitized_reason = re.sub(r'\s+', ' ', sanitized_reason).strip()[:100] # Strict length safety clamp
            
            quarantine_client = blob_service_client.get_blob_client(
                container="invoice-processed", 
                blob=f"quarantine-directory/{filename}"
            )
            quarantine_client.upload_blob(
                backup_bytes, 
                overwrite=True, 
                metadata={"processing_failure_reason": sanitized_reason}
            )
            logging.info(f"[Isolation Diagnostics] Source payload safely moved to: invoice-processed/quarantine-directory/")
        except Exception as storage_fault:
            logging.error(f"[Quarantine Crash] Deadlock failure trying to log failure metadata: {str(storage_fault)}")
            
        raise general_pipeline_error
