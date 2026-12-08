-- disable the CMI payment provider credentials
UPDATE payment_provider
   SET cmi_merchant_id = NULL,
       cmi_merchant_key = NULL,
       cmi_url_gateway = NULL,
       cmi_api_url = NULL,
       cmi_api_username = NULL,
       cmi_api_password = NULL;
