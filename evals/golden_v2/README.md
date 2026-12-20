# LegalAid golden dataset v2

Use `dataset.json` as the evaluation labels and `corpus.json` as the retrieval corpus. This replaces the unvalidated v1 draft. Keep labels and evidence annotations out of the application's retrieval index. Index document text with its stable source section IDs and map each experimental chunk back to those sections.

The benchmark has 50 cases from 50 distinct contract texts across 17 confidentiality-agreement categories. There are 20 Entailment, 20 Contradiction, and 10 NotMentioned labels. Development has 35 cases taken from upstream training data. Held-out has 15 cases taken from upstream test data. No document is shared across these sets. Do not tune on the held-out answers.

## Research and provenance

We reviewed [CUAD](https://www.atticusprojectai.org/cuad/) and [ContractNLI](https://stanfordnlp.github.io/contract-nli/). CUAD provides expert-annotated clause extraction categories. ContractNLI provides a fixed hypothesis, a categorical decision, and annotated evidence spans. We selected ContractNLI for this revision because its published labels directly support deterministic evaluation of legal propositions and evidence retrieval. CUAD examples are not included in this version.

Source attribution is Yuta Koreeda and Christopher D. Manning, *ContractNLI: A Dataset for Document-level Natural Language Inference for Contracts*, Findings of EMNLP 2021, https://aclanthology.org/2021.findings-emnlp.164/. The dataset is CC BY 4.0. The accompanying LICENSE and TERMS are copied from its release. Changes consist of deterministic subset selection, document hashing, stable section IDs, case formatting, split names, and a local scorer. Original hypothesis texts, labels, evidence offsets, document URLs and document texts are preserved. Source URLs identify original documents and have not all been independently checked for continued availability.

## Scoring contract

For each question ID, return a JSON object with `label` (Entailment, Contradiction, or NotMentioned), `cited_section_ids` (a list), and `retrieved_section_ids` (a ranked list). For example, use IDs from the corresponding corpus document, such as `cnli-34:span-0012`. Only valid section IDs in the queried document count as valid citations. Scope each query to its designated document.

Label accuracy is exact equality. Evidence precision, recall, and F1 compare cited section sets with published labels. Citation validity checks membership in the document. These metrics measure annotation agreement and do not certify arbitrary prose or legal advice. Stable sections are publisher-annotated sentences/list items and are independent of application chunking.

Hit@5 and Recall@5 use the first five unique retrieved sections. MRR uses the complete supplied ranking. Unknown IDs occupy rank positions and cannot earn credit. Cases with no labeled evidence are excluded from retrieval/evidence metrics and reported as null, with denominators included in aggregates. Abstention maps to NotMentioned, meaning the document does not establish the proposition. Contradiction is a substantive answer. Missing/invalid predictions count as errors and fail label accuracy. A missing prediction never earns abstention credit.

Run `python3 evals/golden_v2/score.py` to validate data. Run `python3 evals/golden_v2/score.py predictions.json held_out` to score a split, or omit the split for all cases. The output includes category-level and case-level results. Free-text generation quality, required-fact semantics, and legal severity remain outside this deterministic scorer.

## Reproduction

Download https://stanfordnlp.github.io/contract-nli/resources/contract-nli.zip and run `python3 evals/golden_v2/build.py PATH_TO_ARCHIVE`. The builder verifies SHA-256 `e03fc77bbf8b53e2976a250e81d8a294bc3d5e5fb014521e477dee9340d6287b`. It balances categories greedily within fixed label quotas with a deterministic hash tie-break and unique document text. Selected corpus and labels are included, so normal evaluation needs no download.

## Validation and limits

All 50 cases passed structural, source-hash, exact-offset and evidence-reference checks. Scorer checks include perfect reference predictions, missing predictions, and held-out filtering. These checks are not LegalAid performance measurements. No application experiment has been run.

The scope is confidentiality agreements and contractual propositions. These are published benchmark annotations, with no new lawyer review. They are not 50 independently verified vulnerability judgments or court decisions. Dates are explicitly unknown where unverified. Clarification, temporal legal reasoning, statutory citation verification, and broad commercial-contract coverage need additional labels. Public benchmark text may have appeared in model training. A 15-case held-out subset has substantial sampling uncertainty. Upstream annotation errors remain possible. The v1 draft is retained with a deprecation marker for auditability.
