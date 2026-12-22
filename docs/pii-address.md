# PII masking and address extraction

`address_parser.py` extracts `line1`, `landmark`, `city`, and `pincode`
deterministically from each message, so address details can be accumulated
across turns without sending raw address text to a model. The parser supports
English/Hinglish landmark markers, Hindi/Tamil landmark markers, common city
aliases, pincode labels, and alphanumeric house identifiers. The shipment city
can be supplied as context when the customer does not repeat it.

`pii_guard.py` masks the known customer name, explicitly introduced names,
Indian phone formats, email addresses, pincodes, and any known address values.
For address-related prompts, call `mask_for_model(..., address_expected=True)`
with the accumulated fields. It masks the whole message when the address is
incomplete; this is deliberately fail-closed. Do not send raw customer turns or
unmasked address fields to model providers or telemetry.

The parser was replayed locally against all **55** labeled address-update
examples in the supplied, ignored sample file. After Unicode normalization and
whitespace/case normalization, `line1`, `landmark`, and `pincode` matched the
gold fields in all 55 cases, including all 6 Tamil and 22 Hinglish examples.
City is supplied from each example's known city context when not present in the
customer text. The private source dataset is not included in this repository.
