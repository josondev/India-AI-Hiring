import unittest

from address_parser import AddressAccumulator, AddressParser
from pii_guard import PiiMasker


class AddressParserTests(unittest.TestCase):
    def setUp(self):
        self.parser = AddressParser()

    def test_extracts_messy_hinglish_address_and_landmark(self):
        result = self.parser.parse(
            "Address galat hai. Flat 302, Shanti Apartments, Sector 21, "
            "Reliance Fresh ke paas, pincode 226010",
            fallback_city="Lucknow",
        )

        self.assertEqual(
            result.line1, "Flat 302, Shanti Apartments, Sector 21"
        )
        self.assertEqual(result.landmark, "Reliance Fresh")
        self.assertEqual(result.city, "Lucknow")
        self.assertEqual(result.pincode, "226010")

    def test_extracts_tamil_components_and_canonical_city(self):
        result = self.parser.parse(
            "முகவரி: வீட்டு எண் 14, 2வது தெரு, காமராஜ் நகர், "
            "அனுமன் கோவில் அருகில், கோயம்புத்தூர், அஞ்சல் குறியீடு 641021"
        )

        self.assertEqual(
            result.line1, "வீட்டு எண் 14, 2வது தெரு, காமராஜ் நகர்"
        )
        self.assertEqual(result.landmark, "அனுமன் கோவில்")
        self.assertEqual(result.city, "Coimbatore")
        self.assertEqual(result.pincode, "641021")

    def test_accumulates_address_fields_across_customer_turns(self):
        address = AddressAccumulator(self.parser, fallback_city="Bengaluru")

        address.add_turn("Address: House 14, 2nd Cross, Kamaraj Nagar")
        address.add_turn("Landmark: Hanuman temple")
        address.add_turn("Bengaluru pin 560038")

        result = address.fields
        self.assertEqual(result.line1, "House 14, 2nd Cross, Kamaraj Nagar")
        self.assertEqual(result.landmark, "Hanuman temple")
        self.assertEqual(result.city, "Bengaluru")
        self.assertEqual(result.pincode, "560038")

    def test_confirmation_only_turn_does_not_replace_collected_address(self):
        address = AddressAccumulator(self.parser, fallback_city="Pune")

        address.add_turn("House 8, MG Road, near City Library, pin 411001")
        address.add_turn("Haan sahi hai")

        self.assertEqual(address.fields.line1, "House 8, MG Road")
        self.assertEqual(address.fields.landmark, "City Library")
        self.assertEqual(address.fields.pincode, "411001")


class PiiMaskerTests(unittest.TestCase):
    def test_masks_known_name_phone_pin_and_extracted_address_values(self):
        text = (
            "Hello Ramesh Kumar, call 9876543210 at Flat 8 MG Road, "
            "near City Library, Pune 411001"
        )

        masked = PiiMasker().mask(
            text,
            known_names=["Ramesh Kumar"],
            sensitive_values=[
                "Flat 8 MG Road",
                "City Library",
                "Pune",
            ],
        )

        for private_value in (
            "Ramesh Kumar",
            "9876543210",
            "Flat 8 MG Road",
            "City Library",
            "Pune",
            "411001",
        ):
            self.assertNotIn(private_value, masked)

    def test_masks_explicitly_introduced_tamil_name_and_formatted_phone(self):
        masked = PiiMasker().mask(
            "என் பெயர் குமார், என் எண் +91 98765-43210"
        )

        self.assertNotIn("குமார்", masked)
        self.assertNotIn("98765-43210", masked)

    def test_model_masker_fails_closed_for_incomplete_address(self):
        masked = PiiMasker().mask_for_model(
            "My address is Flat 12, near the temple",
            address_expected=True,
        )

        self.assertEqual(masked, "[REDACTED_ADDRESS_MESSAGE]")
        self.assertNotIn("Flat 12", masked)

    def test_model_masker_preserves_intent_but_masks_complete_address(self):
        fields = AddressParser().parse(
            "Flat 8 MG Road, near City Library, Pune 411001"
        )

        masked = PiiMasker().mask_for_model(
            "Please update Flat 8 MG Road, near City Library, Pune 411001",
            address_fields=fields,
            address_expected=True,
        )

        self.assertIn("Please update", masked)
        self.assertNotIn("Flat 8 MG Road", masked)
        self.assertNotIn("City Library", masked)
        self.assertNotIn("411001", masked)


if __name__ == "__main__":
    unittest.main()
