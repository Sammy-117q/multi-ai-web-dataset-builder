import io
import json
import unittest

import openpyxl
import pandas as pd

from app import app, db, ExtractionProject, ScrapedRecord, User
from extractor import extract_structured_data, normalize_fields


class MultiAIDatasetBuilderTestCase(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"

        self.app_context = app.app_context()
        self.app_context.push()
        db.drop_all()
        db.create_all()
        self.client = app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.app_context.pop()

    def test_01_registration_login_and_user_isolation(self):
        # Register User A
        res_a = self.client.post(
            "/register",
            data={
                "full_name": "Alice Researcher",
                "email": "alice@example.com",
                "password": "password123",
                "confirm_password": "password123",
            },
            follow_redirects=True,
        )
        self.assertEqual(res_a.status_code, 200)
        self.assertIn(b"Alice Researcher", res_a.data)

        user_a = User.query.filter_by(email="alice@example.com").first()
        self.assertIsNotNone(user_a)

        # Create a private project for User A
        proj_a = ExtractionProject(
            user_id=user_a.id,
            title="Alice Confidential Healthcare Dataset",
            target_fields=json.dumps(["hospital_name", "specialties"]),
        )
        db.session.add(proj_a)
        db.session.commit()

        # Logout User A and register User B
        self.client.get("/logout", follow_redirects=True)
        res_b = self.client.post(
            "/register",
            data={
                "full_name": "Bob Analyst",
                "email": "bob@example.com",
                "password": "password456",
                "confirm_password": "password456",
            },
            follow_redirects=True,
        )
        self.assertEqual(res_b.status_code, 200)
        self.assertIn(b"Bob Analyst", res_b.data)
        # Verify User B cannot see User A's private project
        self.assertNotIn(b"Alice Confidential Healthcare Dataset", res_b.data)

    def test_02_field_normalization_and_nlp_fallback_extraction(self):
        fields = normalize_fields(
            "organization_name, core_offerings, contact_details",
            include_nlp=True,
        )
        self.assertIn("organization_name", fields)
        self.assertIn("domain_category", fields)
        self.assertIn("sentiment_tone", fields)
        self.assertIn("key_entities", fields)

        mock_scraped = {
            "status": "success",
            "url": "https://example.org/clinic",
            "title": "Nairobi Specialist Medical Centre",
            "meta_description": "24-hour outpatient, renal dialysis, and diagnostic imaging services.",
            "headings": ["Outpatient Clinics", "Renal Care & Dialysis", "Diagnostic Imaging"],
            "main_text": (
                "Nairobi Specialist Medical Centre provides 24-hour emergency care, "
                "renal dialysis, MRI scanning, and specialist outpatient consultations. "
                "Contact us at info@nairobimedical.example.org or +254 700 123456."
            ),
        }

        result = extract_structured_data(mock_scraped, fields, model_offset=0)
        self.assertEqual(result["status"], "success")
        self.assertIn("data", result)
        for f in fields:
            self.assertIn(f, result["data"])

    def test_03_csv_xlsx_and_json_exports(self):
        self.client.post(
            "/register",
            data={
                "full_name": "Export Verifier",
                "email": "verifier@example.com",
                "password": "password789",
                "confirm_password": "password789",
            },
            follow_redirects=True,
        )
        user = User.query.filter_by(email="verifier@example.com").first()

        project = ExtractionProject(
            user_id=user.id,
            title="Commercial Banking Audit",
            target_fields=json.dumps(["bank_name", "account_products"]),
        )
        db.session.add(project)
        db.session.commit()

        record = ScrapedRecord(
            project_id=project.id,
            source_url="https://bank.example.co.ke/personal",
            page_title="Personal Banking Accounts",
            model_used="GPT-OSS 120B",
            extracted_json=json.dumps(
                {
                    "bank_name": "Sample Commercial Bank Kenya",
                    "account_products": ["Transactional Account", "Hekima Savings"],
                }
            ),
        )
        db.session.add(record)
        db.session.commit()

        # Verify CSV Export
        csv_resp = self.client.get(f"/export/{project.id}/csv")
        self.assertEqual(csv_resp.status_code, 200)
        df = pd.read_csv(io.BytesIO(csv_resp.data))
        self.assertEqual(len(df), 1)
        self.assertEqual(df.iloc[0]["Bank Name"], "Sample Commercial Bank Kenya")

        # Verify Excel (.xlsx) Export
        xlsx_resp = self.client.get(f"/export/{project.id}/xlsx")
        self.assertEqual(xlsx_resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_resp.data))
        self.assertIn("Extracted Dataset", wb.sheetnames)
        self.assertIn("Metadata & Audit", wb.sheetnames)

        # Verify JSON Export
        json_resp = self.client.get(f"/export/{project.id}/json")
        self.assertEqual(json_resp.status_code, 200)
        payload = json.loads(json_resp.data.decode("utf-8"))
        self.assertEqual(payload["dataset_metadata"]["total_records"], 1)
        self.assertEqual(
            payload["records"][0]["extracted_data"]["bank_name"],
            "Sample Commercial Bank Kenya",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)