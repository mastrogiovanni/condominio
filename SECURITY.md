# Security Policy & GDPR Compliance

This document outlines the security architecture, data handling policies, and GDPR compliance measures implemented in this software, specifically regarding the integration with third-party LLM aggregators like OpenRouter.

## Overview of Data Flow & Risks

When utilizing AI models via API aggregators such as OpenRouter, data is transmitted across international boundaries (specifically to servers located outside the European Economic Area). Without proper safeguards, this poses potential risks under the General Data Protection Regulation (GDPR), particularly regarding data minimization, international transfers, and storage limitation.

To mitigate these risks, our software implements a strict privacy-first pipeline.

---

## Core Security & Compliance Policies

### 1. Pre-Processing and Pseudonimization
* **Data Masking at Source:** Before any text prompt is sent to external APIs, our application runs an automated pre-processing layer. This layer identifies and replaces Direct Identifiers (PII such as names, email addresses, phone numbers, and physical addresses) with pseudonyms or randomized tokens.
* **Separation of Keys:** The mapping key required to reverse the pseudonimization is stored securely and exclusively within local European infrastructure under strict access control. It is never transmitted to OpenRouter or any third-party model provider.

### 2. Strict Zero Data Retention (ZDR) Enforcement
* **Routed via ZDR Providers:** All API calls routed through OpenRouter are configured to utilize providers adhering to **Zero Data Retention (ZDR)** policies. 
* **No Model Training:** We explicitly ensure that prompts and completions are never stored by upstream providers for training purposes, safeguarding user confidentiality and complying with GDPR Article 5(1)(e) (storage limitation).

### 3. Data Minimization and Purpose Limitation
* Only the context strictly necessary to generate the AI response is processed. 
* Logs maintained on our internal servers are anonymized and purged according to a strict data retention schedule.

---

## Why This Makes the Software GDPR Compliant

By combining technical safeguards with contractual configurations, our architecture aligns with key GDPR principles:

* **Data Protection by Design and by Default (Art. 25 GDPR):** Pseudonimization and local pre-processing ensure that privacy controls are built directly into the software's core workflow rather than added as an afterthought.
* **Lawfulness, Fairness, and Transparency (Art. 5(1)(a) GDPR & Recital 28):** Pseudonimization significantly reduces the risk to data subjects. Once data is effectively pseudonimized at the source, it ceases to be directly linked to an identified natural person without the securely held local key.
* **Integrity and Confidentiality (Art. 32 GDPR):** Enforcing encrypted transport layers (TLS 1.3), restricted key storage, and ZDR API parameters guarantees that data is protected against unauthorized access during transit and processing.

## Reporting a Security Vulnerability

If you discover a security vulnerability or a potential GDPR compliance issue within this project, please do not open a public issue. Instead, contact our security team directly at [insert-contact-email]. All reports will be investigated promptly.

