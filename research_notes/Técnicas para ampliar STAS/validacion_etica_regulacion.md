# Validation science, fairness, and regulation required to responsibly extend STAS

Scope: techniques and obligations that STAS (a hiring decision-support tool that simulates a candidate's effect on a team collaboration graph using GitHub/Slack/Jira telemetry, plus a Claude-based skill extractor and attrition-risk and bus-factor analyses of current employees) would need to be valid, fair and legal. Status as of 12 December 2026. Not legal advice.

Notation used per item: **What / Why for STAS / Difficulty (L/M/H) / Product area affected**.

Source-quality note: Some URLs below are stable primary-text links (EUR-Lex, eCFR, arXiv, publisher DOIs) that the researcher already knew and did not re-fetch in this session. Those are marked "(primary text, not re-fetched)". Everything about 2025–2026 status came from live search results in this session.

---

## 1. Predictive validity: SIOP Principles, the Uniform Guidelines, and how to validate STAS scores

### Takeaway
STAS scores (Δcloseness, silo risk, time-to-value) are a "selection procedure" in the I-O psychology and legal sense. They need documented evidence that the scores predict job-relevant criteria, using the SIOP Principles (2018), the 2023 SIOP AI-assessment recommendations, and UGESP (29 CFR 1607) where adverse impact exists. No such evidence exists yet. The most realistic route is a time-split backtest on historical hires using graph snapshots, followed by a prospective predictive study.

### Cited Findings
- SIOP says its professional guidelines apply to *all* selection procedures, including technology-based hiring and promotion procedures that use AI, ML and other novel assessment techniques — [SIOP Statement on the Use of AI](https://www.siop.org/wp-content/uploads/2024/10/SIOP-Statement-on-the-Use-of-Artificial-Intelligence.pdf)
- SIOP's January 2023 "Considerations and Recommendations for the Validation and Use of AI-Based Assessments for Employee Selection" is built around four criteria: (1) accuracy in predicting future job performance, (2) consistency of scores on re-assessment (reliability), (3) fairness and lack of bias, and (4) operational considerations for appropriate use. It also recommends documenting the decisions made while creating and validating the tool and its algorithms, so external audits are possible — [SIOP AI Guidelines (PDF)](https://www.siop.org/Portals/84/SIOP-AI%20Guidelines-Final-010323.pdf); [SIOP announcement](https://siop.org/post/siop-releases-recommendations-for-ai-based-assessments)
- The 2018 SIOP Principles define validity as "the degree to which evidence and theory support the interpretations of test scores for proposed uses". The Principles go beyond the 1978 Uniform Guidelines in several areas. Sample-size limits are a known problem both for traditional correlation-based validation and for ML-based validation — [Tippins testimony to EEOC, Jan 2023](https://www.eeoc.gov/index%2Ephp/meetings/meeting-january-31-2023-navigating-employment-discrimination-ai-and-automated-systems-new/tippins%2C%20ph.d.)
- In March 2026 SIOP published a practitioner guide, "Evaluating and Selecting AI Vendors" — [SIOP PDF](https://www.siop.org/wp-content/uploads/2026/03/Evaluating-and-Selecting-AI-Vendors.pdf). The researcher did not read its contents.
- Under UGESP (29 CFR Part 1607), a selection procedure that has adverse impact must be validated. The Guidelines recognise criterion-related, content and construct validity (§1607.5, §1607.14). They require documentation (§1607.15) and a search for alternatives with less adverse impact (§1607.3(B)). The four-fifths rule of thumb is in §1607.4(D) — [eCFR 29 CFR 1607](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-XIV/part-1607) (primary text, not re-fetched). Commentary says UGESP remains in force even though the EEOC withdrew its AI guidance — [National Law Review](https://natlawreview.com/article/federal-government-quietly-removed-its-ai-hiring-guidance-four-states-are-writing)
- Benchmark: Sackett, Zhang, Berry & Lievens (2022) revised the classic meta-analytic validities downward to correct for over-correction of range restriction. Structured interviews came out as the top predictor (mean operational validity about .42) — [Sackett et al., J. Applied Psychology 2022, doi:10.1037/apl0000994](https://doi.org/10.1037/apl0000994) (primary text, not re-fetched; check exact values before quoting)

### Inferences (how to run a STAS validation study)
- **Define criteria first (job analysis).** STAS predicts *team-level* network change, while hiring law and the SIOP framework judge *individual* job-related criteria. The criterion set needs to be stated in advance. Candidates: (a) ramp-up / time-to-first-merged-PR or time-to-independent-review, (b) 12-month manager performance rating (beware criterion contamination if managers saw STAS scores), (c) 12–24-month voluntary retention, (d) observed post-hire Δcloseness and silo metrics from real telemetry. That last criterion lets STAS check its own simulated prediction against what actually happened, which is a calibration test and *not* evidence of job performance. **Difficulty: M. Area: `simulation/`, analysis router, new `validation/` module.**
- **Backtest with historical graph snapshots (retrospective "predictive" design).** For each past hire h with start date t₀: rebuild G_base from telemetry strictly before t₀, simulate h using only *pre-hire* information (the CV or profile available at hire time; never post-hire skills), store the predicted score, then measure criteria at t₀+90/180/365 days. Leakage risks: telemetry from after t₀, a team composition that later changed, and re-extracting the CV with a newer Claude model. Snapshots need to be versioned in Neo4j (time-stamped edges or snapshot labels), and seeds and model IDs pinned so runs reproduce. CLAUDE.md already fixes simulations to be deterministic per seed. **Difficulty: H. Area: `graph/` migrations (temporal edges), Airflow `graph_rebuild` DAG, `simulation/`.**
- **Range restriction.** Only hired people have outcomes, so observed correlations are attenuated. Report both uncorrected and range-restriction-corrected r (Thorndike Case II, or the indirect-RR methods discussed by Sackett et al. 2022). Do not over-correct.
- **Incremental validity.** Regress criteria on existing predictors (structured interview score, work-sample) and then add the STAS score. Report ΔR² and its confidence interval. Without incremental validity over a structured interview, STAS adds legal and ethical risk with no predictive gain.
- **Sample size.** A typical company has dozens of hires per team per year. Detecting r≈.20 with 80% power needs roughly n≈190. Expect to pool across teams (multilevel models with team random effects) and report wide CIs honestly. Flag this as a core limitation in the model card.
- **Reliability.** Monte Carlo variance (seed-to-seed) is one component. Test–retest across adjacent graph snapshots (week t vs t+1) is the psychometrically relevant one. Profile-extraction reliability needs checking too: run the Claude extractor several times on the same CV and compute ICC or Cohen's κ on extracted skills.
- **Construct validity.** Show which construct the score measures, for example "expected change in information-flow reach". It must not proxy tenure, seniority, office presence or language (see Section 2). Report convergent and discriminant correlations against those nuisance variables.
- **Prospective study.** After the backtest, run a "shadow mode" period: compute STAS scores but hide them from decision-makers, which avoids criterion contamination and self-fulfilling effects. Compare outcomes later. This is the cleanest predictive-validity design.

### Gaps
- The researcher did not read the full text of the 2018 SIOP Principles or the 2023 SIOP AI document, so exact recommended statistics and sample-size guidance are unverified.
- No published validation study of *network-position-based* hiring scores was found. STAS would be novel, which means no external evidence base exists.
- UGESP's application to team-level simulated metrics (rather than individual test scores) is untested legally.

---

## 2. Algorithmic fairness: adverse impact, metrics, network-specific bias, mitigation

### Takeaway
STAS needs routine adverse-impact analysis (four-fifths rule plus statistical significance) on every score it outputs. Its main *specific* risk is that network position from telemetry is structurally correlated with protected or quasi-protected characteristics: homophily makes minorities rank lower in centrality, remote or part-time staff and non-native speakers produce fewer and sparser digital traces, and remote work itself makes networks more siloed. Mitigations exist at the data, metric, model and decision layers. None removes the need for auditing.

### Cited Findings
- Four-fifths rule: if a group's selection rate is below 80% of the most-favoured group's rate, adverse impact may be present. The EEOC's (now removed) AI guidance endorsed this heuristic — [National Law Review](https://natlawreview.com/article/federal-government-quietly-removed-its-ai-hiring-guidance-four-states-are-writing)
- US federal posture: the EEOC removed its AI employment guidance from eeoc.gov in January 2025 after the Biden AI executive order was rescinded, and said it was "reviewing" the documents. Commentary says a later Trump action against disparate-impact liability makes AI-bias claims harder federally, which shifts enforcement to states and private plaintiffs — [TechTarget](https://www.techtarget.com/enterprise-software/news/366619335/Trump-actions-could-undermine-EEOC-AI-bias-efforts); [Bloomberg Law](https://news.bloomberglaw.com/employment/trumps-disparate-impact-blow-makes-ai-bias-claims-even-tougher)
- State divergence, per one analysis: California uses disparate impact with vendor liability, Illinois disparate impact with a private right of action, Texas intent-only, and Colorado reasonable care with an affirmative defense — [National Law Review](https://natlawreview.com/article/federal-government-quietly-removed-its-ai-hiring-guidance-four-states-are-writing)
- Remote work and network structure: a study of about 61,000 Microsoft employees found that firm-wide remote work made collaboration networks more static and siloed, with fewer bridges between groups. Cross-group collaboration time fell by about 25% of pre-pandemic levels — [Yang et al., Nature Human Behaviour 2021 (Berkeley Haas summary)](https://newsroom.haas.berkeley.edu/research/when-everyone-works-remotely-communication-and-collaboration-suffer-study-finds/); [Microsoft Research page](https://www.microsoft.com/en-us/research/?p=772330); paper DOI [10.1038/s41562-021-01196-4](https://doi.org/10.1038/s41562-021-01196-4) (primary text, not re-fetched)
- Homophily and minority ranking: Karimi et al. showed analytically and empirically that in networks with homophily and unequal group sizes, degree-based rankings (and centrality more broadly) systematically under-rank the minority group — [Karimi et al., Scientific Reports 2018](https://www.nature.com/articles/s41598-018-29405-7) (primary text, not re-fetched)
- Fair graph embedding: FairWalk (Rahman, Surma, Backes, Zhang, IJCAI 2019, pp. 3289–3295) showed node2vec embeddings carry group bias in recommendation. It changes the random walk to sample neighbours evenly across sensitive-attribute groups, which reduces bias under several fairness metrics while largely keeping utility — [IJCAI proceedings](https://www.ijcai.org/proceedings/2019/456); [PDF](https://yangzhangalmo.github.io/papers/IJCAI19.pdf)
- Fairness definitions: equalized odds and equal opportunity (equal TPR/FPR across groups) — [Hardt, Price, Srebro 2016, arXiv:1610.02413](https://arxiv.org/abs/1610.02413). Impossibility results show calibration and balance of error rates cannot all hold at once when base rates differ — [Kleinberg, Mullainathan, Raghavan 2016, arXiv:1609.05807](https://arxiv.org/abs/1609.05807); [Chouldechova 2017, arXiv:1703.00056](https://arxiv.org/abs/1703.00056) (primary texts, not re-fetched)
- An audit of 18 algorithmic pre-employment vendors found most made vague claims about validation and bias mitigation, often relying on the four-fifths rule alone and removing adverse impact through score adjustment — [Raghavan, Barocas, Kleinberg, Levy, FAT* 2020, arXiv:1906.09208](https://arxiv.org/abs/1906.09208) (primary text, not re-fetched)
- Illinois HB 3773 explicitly bars using ZIP code as a proxy for protected classes — [SHRM](https://shrm.org/topics-tools/tools/express-requests/illinois-amends-the-human-rights-act-to-limit-the-use-of-predict). This is the statutory form of the general "proxy variable" problem, which network position also raises.

### Inferences (STAS-specific bias sources and mitigations)
Bias sources, mapped to STAS's components:
1. **Homophily → centrality penalty for minority groups** (Karimi). Any score that rewards a candidate for linking to already-central people, or that ranks incumbents by centrality for attrition or bus factor, inherits this effect. *Area: `simulation/metrics.py`, analysis router.*
2. **Remote/hybrid and timezone effects** (Yang et al.). Remote staff appear more peripheral, and remote *teams* look more siloed. Silo-risk scores may therefore encode work-location rather than collaboration quality. Disability and caregiving status correlate with remote work, which creates a proxy-discrimination risk. *Area: Kafka telemetry ingestion, metrics.*
3. **Part-time / reduced hours / leave.** Fewer events per calendar week means lower weighted degree and closeness. Normalise edge weights per *working* hour or FTE, and mask parental, medical or other leave windows. Leave is often linked to sex, pregnancy and disability. *Area: `pipelines/kafka`, graph rebuild DAG.*
4. **Language and communication style.** Non-native speakers and some neurodivergent employees may write fewer or shorter Slack messages, or communicate in DMs or meetings that are not captured. Thread-count-based edges under-measure their collaboration. *Area: Slack consumer edge-weighting.*
5. **Channel coverage bias.** GitHub, Slack and Jira capture engineering-style work. Roles that collaborate in meetings, documents or on site are invisible, so "measurement absence" gets treated as "isolation".
6. **Candidate-side asymmetry.** Incumbents are represented by observed telemetry, while candidates are represented by an LLM-extracted profile plus assumed edges. Differences in CV writing (gender, nationality, career gaps) pass through the Claude extractor into simulated edges. Extractor outputs need group-wise audits, for example via counterfactual CV tests that swap names, gendered terms, school or country while keeping skills fixed.

Mitigation catalogue (difficulty / area):
- **Adverse-impact reporting on every score band**: impact ratios per sex, race/ethnicity and intersectional categories, as NYC LL144 requires (Section 3), plus Fisher exact or z-tests and confidence intervals because samples are small. Ratios for groups under about 2% of the sample should be flagged as unstable. *L–M; new audit dashboard.*
- **Pre-processing**: exposure normalisation (events per FTE-hour), leave masking, channel-coverage weights, and dropping edges that encode location (e.g., office-Slack channels). *M; pipelines.*
- **Metric choice**: report closeness on undirected, weight-normalised graphs, and compare against degree-preserving null models so "low centrality" is judged relative to structural expectation. Consider a group-fair centrality variant or re-ranking (e.g., FairWalk-style balanced sampling in any embedding or link-prediction step that forecasts the candidate's new edges). *M–H; `simulation/`.*
- **Fair link prediction for candidate insertion**: if STAS predicts the candidate's future ties, constrain predictions so expected tie formation does not differ by group for equal skill (FairWalk; fairness-aware link prediction literature). *H; Monte Carlo engine.*
- **Decision-layer safeguards**: never use STAS as a pass/fail gate. Present it as one factor beside structured interviews, and prohibit ranking or auto-rejection. This reduces both legal exposure and the effect of residual bias. *L; product/UI.*
- **Less-discriminatory-alternative search** (UGESP §1607.3(B)): for each model release, document alternative metric configurations and their adverse impact, and pick the one with the least adverse impact among those with comparable validity. *M; release process.*
- **Fairness-metric selection documented in the model card**, with the Kleinberg/Chouldechova impossibility trade-off stated explicitly.

### Gaps
- No empirical study was found measuring bias in *closeness centrality* from Slack/GitHub telemetry specifically for non-native speakers or part-time workers. These are well-founded hypotheses, not measured effects.
- The fair-link-prediction literature beyond FairWalk (e.g., Masrour et al. AAAI 2020; FairGNN, Dai & Wang WSDM 2021) was not verified with URLs in this session.
- Collecting protected-attribute data for audits is itself regulated. GDPR Art. 9 and AI Act Art. 10(5) allow it only under strict conditions (see Section 3), and the right mechanism varies by jurisdiction.

---

## 3. Regulation as of December 2026

### Takeaway
In the EU, STAS is clearly a **high-risk AI system** (Annex III §4, employment). The Digital Omnibus on AI, Regulation (EU) 2026/1744, in force 27 July 2026, **postponed Annex III high-risk obligations from 2 Aug 2026 to 2 Dec 2027**. The workplace emotion-recognition ban has applied since 2 Feb 2025. GDPR (Arts. 22, 88, 35, 9) and German co-determination apply now. In the US: NYC LL144 is in force with tightening enforcement; Illinois HB 3773 has been in force since 1 Jan 2026 (IDHR rules pending); California CRD ADS rules have applied since 1 Oct 2025, with CPPA ADMT compliance due 1 Jan 2027; Colorado's AI Act was replaced and pushed to 2027, with enforcement litigation pending. Mexico's new LFPDPPP (in force 21 Mar 2025) adds a right to object to automated decisions.

### Cited Findings

**EU AI Act (Regulation (EU) 2024/1689) and Digital Omnibus**
- Text: [EUR-Lex, Reg. 2024/1689](https://eur-lex.europa.eu/eli/reg/2024/1689/oj) (primary text, not re-fetched). Annex III point 4 lists as high-risk: (a) AI for recruitment or selection, notably targeted job ads, analysing and filtering applications, and evaluating candidates; and (b) AI for decisions affecting terms of work relationships, promotion or termination, for task allocation based on individual behaviour or personal traits, or for monitoring and evaluating the performance and behaviour of persons in such relationships. Art. 6(3) lets an Annex III system escape high-risk status if it poses no significant risk, but this exemption *never* applies where the system profiles natural persons. Art. 5(1)(f) prohibits AI that infers emotions of natural persons in the workplace (except for medical or safety reasons); this prohibition has applied since 2 Feb 2025.
- Digital Omnibus on AI: provisional political agreement on 6 May 2026, confirmed by Member State representatives on 13 May 2026. Annex III high-risk deadline moved to **2 Dec 2027**, Annex I to **2 Aug 2028**. The AI literacy duty (Art. 4) is softened to "support" literacy. The legal basis for processing special-category data for bias detection and correction is extended beyond high-risk providers to all AI systems and GPAI models, under strict necessity. A new Art. 5 prohibition covers nudifier and CSAM-generating systems, with transition to 2 Dec 2026 — [Gibson Dunn](https://www.gibsondunn.com/eu-ai-act-omnibus-agreement-postponed-high-risk-deadlines-and-other-key-changes/)
- Adoption: published in the OJ on 24 July 2026 as **Regulation (EU) 2026/1744**, in force 27 July 2026. The deferral covers the high-risk chapter; most transparency obligations were not delayed — [White & Case](https://www.whitecase.com/insight-alert/eu-ai-omnibus-enters-force-amending-ai-act). The Parliament Legislative Observatory reports plenary approval on 16 June 2026 and Council adoption on 29 June 2026 — [EP Legislative Train](https://www.europarl.europa.eu/legislative-train/spotlight-Simplification%202024-2029/file-digital-omnibus-on-ai). *Conflict:* one EPRS note gives a different adoption date (29 May 2026), so verify against the OJ.
- Before adoption, the trilogue had stalled ahead of the Aug 2026 deadline, and an earlier Commission draft tied application to the availability of standards with a backstop — [Bird & Bird](https://www.twobirds.com/en/insights/2026/digital-omnibus-on-ai-trilogue-stalls-ahead-of-the-ai-act-deadline); [Winston Taylor](https://www.winstontaylor.com/insights/ai-act-rules-on-high-risk-ai-delayed-as-ai-digital-omnibus-agreed). The final text uses fixed dates.
- Obligations that will apply to STAS-as-provider from 2 Dec 2027 — [EUR-Lex, Reg. 2024/1689](https://eur-lex.europa.eu/eli/reg/2024/1689/oj) (primary text, not re-fetched):
  - Art. 9 risk management system
  - Art. 10 data governance, including bias examination; 10(5) special-category data for bias detection
  - Art. 11 + Annex IV technical documentation
  - Art. 12 automatic logging
  - Art. 13 transparency and instructions for use
  - Art. 14 human oversight, including the ability to disregard or override output and awareness of automation bias
  - Art. 15 accuracy, robustness, cybersecurity
  - Art. 17 quality management system
  - Art. 43 conformity assessment; Annex III point 4 systems use internal control (Annex VI)
  - Art. 47–49 EU declaration of conformity, CE marking, registration in the EU database
  - Art. 72 post-market monitoring
  - Art. 73 serious-incident reporting

  Obligations for STAS's customers as deployers (Art. 26):
  - use per the instructions
  - assign competent human oversight
  - keep logs for at least 6 months
  - **inform workers' representatives and affected workers before putting a high-risk system into service at the workplace** (Art. 26(7))
  - inform natural persons subject to decisions (Art. 26(11))

  Art. 86 gives affected persons a right to an explanation of the role of the AI system in decisions taken on the basis of high-risk outputs. Penalties (Art. 99): up to €35M or 7% of turnover for prohibited practices, and up to €15M or 3% for most other violations.

**GDPR and CJEU case law**
- GDPR Art. 22 (decisions based solely on automated processing with legal or similarly significant effects), Art. 88 (Member-State rules for employment data), Art. 35 (DPIA, which is required for systematic evaluation and monitoring of employees), Art. 9 (special categories), Arts. 13–15 (information and access, including "meaningful information about the logic involved"), Art. 21 (objection) — [EUR-Lex GDPR](https://eur-lex.europa.eu/eli/reg/2016/679/oj) (primary text, not re-fetched)
- CJEU C-203/22 *Dun & Bradstreet Austria* (27 Feb 2025): the controller must explain "the procedure and principles actually applied" so the data subject understands which of their data were used and how. Handing over the algorithm itself is *not* a sufficient explanation. The explanation must let the person exercise Art. 22(3) rights (human intervention, expressing a view, contesting). Where trade secrets are claimed, the information must go to the supervisory authority or court, which balances the interests — [CURIA press release](https://curia.europa.eu/jcms/upload/docs/application/pdf/2025-02/cp250022en.pdf); [CMS commentary](https://cms.law/en/fra/news-information/cjeu-landmark-ruling-on-the-right-of-access-and-automated-decision-making)
- CJEU C-634/21 *SCHUFA* (Dec 2023): a probability score can itself be an Art. 22 "decision" when a third party draws strongly on it. *This search did not verify the holding; it comes from background knowledge and should be checked on CURIA.* If confirmed, the implication for STAS is that a score which recruiters rely on heavily could fall under Art. 22 even if a human formally signs off.

**Germany: works council co-determination (BetrVG)**
- § 87(1) No. 6 BetrVG: the works council has a mandatory co-determination right over technical systems *objectively capable* of monitoring employee behaviour or performance. The employer's actual intent to monitor is irrelevant (BAG 1 ABR 7/15; date reported as 13.12.2016, inconsistently cited). BAG 8 Mar 2022 (1 ABR 20/21) applied this to Microsoft Office 365. ArbG Hamburg (24 BVGa 1/24) denied co-determination for ChatGPT used via employees' private browser accounts. Many detailed questions lack Federal Labour Court rulings — [CMS: IT-Mitbestimmung und KI](https://cms.law/en/deu/legal-updates/it-mitbestimmung-und-ki); [LTO on ArbG Hamburg](https://www.lto.de/recht/hintergruende/h/arbg-hamburg-24bvga-1-24-chatgpt-einsatz-arbeit-beteiligung-betriebsrat); [Taylor Wessing, June 2026](https://www.taylorwessing.com/de/insights-and-events/insights/2026/06/ki-als-arbeitsmittel-warum-die-mitbestimmung-frueh-mitdenken)
- Practice: §§ 90, 94, 95 BetrVG (information on technical installations, personnel questionnaires, selection guidelines) may also apply to selection tools — [CMS: Einführung von KI – Einbindung des Betriebsrats](https://cms.law/de/deu/legal-updates/einfuehrung-von-ki-im-unternehmen-einbindung-des-betriebsrats). (§§ 94/95 come from the researcher's background knowledge; the cited page was not read in full.)

**United States**
- **NYC Local Law 144 (AEDT)**: in force and enforced since July 2023. It requires an annual independent bias audit (selection or scoring-rate impact ratios by sex, race/ethnicity and intersectional categories), public posting of a summary, and candidate notice at least 10 business days before use — [NYC DCWP final rule](https://rules.cityofnewyork.us/rule/automated-employment-decision-tools-updated/) (primary text, not re-fetched). A NY State Comptroller audit (2 Dec 2025, covering July 2023–June 2025) found DCWP's enforcement "ineffective": in a sample of 32 companies DCWP found 1 instance of non-compliance, while auditors found at least 17 potential instances. DCWP agreed to adopt most recommendations in part or in full — [NY OSC audit](https://www.osc.ny.gov/state-agencies/audits/2025/12/02/enforcement-local-law-144-automated-employment-decision-tools); [DLA Piper](https://www.dlapiper.com/en/insights/publications/2026/01/critical-audit-of-nyc-ai-hiring-law-signals-increased-risk-for-employers). Penalties of up to $1,500 per violation are cited, and commentators expect more enforcement. No 2026 enforcement actions were found.
- **Illinois HB 3773** (amends the Illinois Human Rights Act): effective 1 Jan 2026. It prohibits AI use that results in discrimination in recruitment, hiring, promotion, discharge and related decisions, prohibits ZIP code as a proxy, and requires notice to employees and applicants. It has no bias-audit mandate. IDHR proposed notice rules (44 Ill. Adm. Code 2520, Subpart J) on 15 May 2026, then temporarily withdrew them around June 2026; the statutory duties still apply — [SHRM](https://shrm.org/topics-tools/tools/express-requests/illinois-amends-the-human-rights-act-to-limit-the-use-of-predict); [Seyfarth](https://www.seyfarth.com/news-insights/illinois-department-of-human-rights-temporarily-withdraws-proposed-rules-on-use-of-artificial-intelligence-in-employment.html); [Ogletree](https://ogletree.com/insights-resources/blog-posts/illinois-steps-up-ai-regulation-in-employment-key-takeaways-for-employers/). The Illinois AI Video Interview Act (2020) also exists but probably does not apply because STAS does not analyse video.
- **California**: the Civil Rights Council's automated-decision-system (ADS) employment regulations under FEHA took effect **1 Oct 2025**. They cover anti-discrimination liability, including for agents and vendors, record retention, and anti-bias testing as relevant to defences — [Covington/Inside Privacy](https://www.insideprivacy.com/artificial-intelligence/navigating-californias-new-and-emerging-ai-employment-regulations/). CPPA ADMT regulations under CCPA cover "significant decisions" including employment and require pre-use notice, opt-out or appeal rights, access rights, and risk assessments. Compliance is due **1 Jan 2027**, including for ADMT already in use; risk assessments for 2026–27 must be submitted by 1 Apr 2028. ADMT is limited to technology that "replaces or substantially replaces" human decision-making, and nominal human review does not take a system outside that scope — [Akin Gump](https://www.akingump.com/en/insights/alerts/new-california-regulations-regarding-employer-use-of-automated-decision-making-technology-compliance-required-by-january-1-2027); [Littler](https://www.littler.com/news-analysis/asap/californias-automated-decisionmaking-technology-regulations-seven-steps); [Privacy World, Oct 2026](https://www.privacyworld.blog/2026/10/us-employers-face-evolving-state-obligations-for-human-resources-ai-admt-use/). SB 7 ("No Robo Bosses Act") passed the Legislature; **this search did not confirm whether it was signed or vetoed**.
- **Colorado AI Act (SB 24-205)**: originally effective 1 Feb 2026, then delayed to 30 June 2026 by SB 25B-004. Several 2026 sources report that its core was repealed and replaced by **SB 26-189** (signed May 2026, effective **1 Jan 2027**). On 27 Apr 2026 a federal magistrate judge approved a stipulation barring state enforcement of SB 24-205 or replacement legislation, in litigation brought by xAI — [CASRAI](https://casrai.org/guides/colorado-ai-act-explained); [Vaquill](https://www.vaquill.ai/blog/colorado-ai-act-explained-from-the-statute); [AvailableLaw](https://availablelaw.com/blog/colorado-ai-act-in-effect-2026). **Low-confidence and conflicting sources (no law-firm or official confirmation found); verify against leg.colorado.gov.** As enacted, SB 24-205 required high-risk AI developers and deployers in "consequential decisions" (including employment) to use reasonable care, carry out impact assessments, give notice, offer adverse-decision explanations and appeal, and report to the AG — [Colorado SB24-205 summary](https://www.ailawsbystate.com/law/co/sb-24-205-colorado-artificial-intelligence-act).

**Mexico / LatAm**
- The new **LFPDPPP** was published in the DOF on 20 Mar 2025 and took effect the next day, repealing the 2010 law. INAI was dissolved and its private-sector data-protection powers moved to the Secretaría Anticorrupción y Buen Gobierno. It adds a **right to object to automated processing that evaluates personal aspects without human intervention and significantly affects the data subject**. It also adds stronger data-quality and confidentiality duties. Commentators flag legal uncertainty for algorithmic recruitment — [Hogan Lovells](https://www.hoganlovells.com/es/publications/mexicos-new-federal-data-protection-law-what-it-means-for-companies); [Littler (ES)](https://www.littler.com/news-analysis/asap/mexico-tiene-nueva-ley-en-materia-de-proteccion-de-datos-personales); [AMDA analysis](https://www.amda.mx/wp-content/uploads/2025/04/anexo%201%20de%20circular%2023%20de%202025.pdf); [official text](https://www.diputados.gob.mx/LeyesBiblio/pdf/LFPDPPP.pdf)

### Inferences
- **The EU classification is not borderline.** Candidate evaluation falls under Annex III 4(a). Attrition-risk and bus-factor analyses of *current employees* very likely fall under 4(b) ("monitoring and evaluating performance and behaviour"). STAS profiles individuals, so the Art. 6(3) escape route is closed. The Omnibus gives about 12 months (until 2 Dec 2027) to build the Art. 9–17 apparatus. It is a runway, not an exemption.
- **Emotion-recognition line.** STAS must never add sentiment or emotion inference on Slack text about individual employees, e.g., "frustration" as an attrition signal. In the EU that would be a prohibited practice now, not in 2027. Any planned "Slack sentiment" feature should be dropped or restricted to non-inferential aggregates after legal review.
- **GDPR Art. 22 exposure** depends on how much recruiters rely on STAS (SCHUFA logic, if confirmed). Dun & Bradstreet means a contest flow must provide per-decision explanations: which telemetry, which simulated edges, which parameters. Exporting source code is not enough.
- **US**: STAS likely meets LL144's AEDT definition if used to "substantially assist" hiring decisions for NYC positions. That means an independent bias audit before use, a published summary and a 10-business-day notice. California CPPA ADMT applies from 1 Jan 2027 if STAS "substantially replaces" human judgement. Positioning STAS as advisory is not enough on its own.
- **Mexico**: offering human review and an opposition channel for candidates and employees covers the LFPDPPP right to object.

### Gaps
- The Omnibus final text was not read directly. Check whether it changed Art. 26(7) worker-information duties, Art. 49 registration for Annex III systems, or Art. 4 wording beyond what Gibson Dunn summarises.
- Colorado status is uncertain (sources conflict, none official).
- California SB 7's final status was not determined.
- Brazil (LGPD Art. 20, the right to review automated decisions) and the pending Brazilian AI bill (PL 2338/2023) were not researched in this session.
- The Art. 88 implementing law in Germany (a planned Beschäftigtendatengesetz) remains a draft; its status was not checked.

---

## 4. Ethics of workplace surveillance and people analytics (ONA)

### Takeaway
Organisational network analysis carries distinctive harms beyond privacy: people can be re-identified from network position even in "anonymised" graphs, and non-central people can be harmed in personnel decisions. Consent is weak in employment, and measurement invites gaming (Goodhart/Campbell effects). STAS should apply ONA ethics guidelines (Borgatti & Molina), state purposes transparently, aggregate, and design so metrics are hard to game.

### Cited Findings
- Borgatti & Molina's ethics guidelines for organisational network research identify three main concerns: privacy violations, psychological harm, and harm to individuals' standing. They warn explicitly that management might fire non-central workers based on network analysis. They also note that **names can often be deduced from network position even when identities are hidden**, and that consent from all participants puts the analyst on firmer ground — [LibreTexts summary of Borgatti & Molina](https://biz.libretexts.org/Courses/Lumen_Learning/Principles_of_Management_II_(Lumen)/07%3A_Social_Networks/7.05%3A_Ethical_Considerations_With_Social_Network_Analysis)
- Network research in organisations needs ethical attention throughout the project, not only at ethics-board approval, and this is more pressing in business settings than in many other fields — [Cronin et al., "Ethical Implications of Network Data in Business" (2020)](https://e-space.mmu.ac.uk/634308/1/29591%20CRONIN_Ethical_Implications_of_Network_Data_in_Business_2020.pdf)
- Monitoring can lower productivity among workers who feel distrusted. Ethical monitoring requires transparency about what is collected, why, and how it is used — [MIT Sloan Management Review](https://sloanreview.mit.edu/article/how-to-monitor-remote-workers-ethically); [Deloitte, ethical data use in collaboration](https://www2.deloitte.com/us/en/pages/human-capital/articles/ethical-data-use-in-collaboration.html)
- In Germany, objective capability to monitor (not intent) triggers co-determination (Section 3), which in effect turns ONA transparency into a legal requirement — [CMS](https://cms.law/en/deu/legal-updates/it-mitbestimmung-und-ki)

### Inferences
- **Consent is not a reliable legal basis for employees** (power imbalance; EU data-protection guidance on processing at work). For EU deployments STAS should rely on legitimate interest plus a DPIA plus works-council agreements, and offer *voluntary participation* features as an ethical layer rather than as the legal basis. (The EDPB/WP29 Opinion 2/2017 on data processing at work was not re-fetched; see Gaps.)
- **Goodhart risk**: once employees learn that PR-review counts or Slack thread replies raise their "centrality", they will produce low-value reviews and messages. That degrades the signal and the code-review process. Mitigations:
  - do not show individual centrality to managers
  - use quality-weighted edges (e.g., reviews with substantive comments, merged outcomes)
  - cap per-person event weights (log-scaling)
  - monitor for distribution shifts after disclosure
  - re-validate after any change in what employees are told
- **Re-identification**: team-level graphs with fewer than about 5–10 nodes are trivially re-identifiable. Apply minimum aggregation thresholds and k-anonymity on any exported view.
- **Purpose limitation**: telemetry collected for "team collaboration analytics" should not be reused for individual performance or termination decisions without a fresh legal basis, notice and works-council agreement. Under the AI Act that reuse would also be Annex III 4(b).
- **Attrition-risk scoring of individuals** is the most ethically fraught feature: it can be self-fulfilling (people flagged as at-risk get passed over) and is likely high-risk. Consider restricting it to team-level aggregates.

### Gaps
- The original Borgatti & Molina (2005, *Social Networks*) paper and later CSCW/FAccT work on workplace-analytics ethics (e.g., studies of Microsoft Viva Insights or Workplace Analytics privacy design) were not fetched. No vendor documentation on minimum-group-size thresholds was verified.
- No empirical study was found on employees gaming code-review or Slack metrics after ONA disclosure. The Goodhart risk is inferred, not measured.
- WP29 Opinion 2/2017 / EDPB guidance on employee consent was not re-fetched this session.

---

## 5. Human-in-the-loop, explainability and documentation

### Takeaway
High-risk status means STAS needs a documented risk-management system, Annex IV technical documentation, automatic logging, instructions for use, effective human oversight and post-market monitoring. GDPR and CJEU case law add per-decision explanations and contestability. Model cards and datasheets are the practical scaffolding.

### Cited Findings
- AI Act Arts. 9, 11 + Annex IV, 12, 13, 14, 17, 26, 72, 86 — [EUR-Lex Reg. 2024/1689](https://eur-lex.europa.eu/eli/reg/2024/1689/oj) (primary text, not re-fetched). Art. 14 requires that overseers can understand the system's capacities and limits, stay aware of automation bias, correctly interpret output, and decide not to use, disregard, override or reverse the output.
- Explanation must describe the procedure and principles actually applied, in an intelligible way that enables contestation (C-203/22) — [CURIA](https://curia.europa.eu/jcms/upload/docs/application/pdf/2025-02/cp250022en.pdf)
- SIOP recommends documenting the decisions made in creating and validating the tool, to support external audits — [SIOP AI Guidelines](https://www.siop.org/Portals/84/SIOP-AI%20Guidelines-Final-010323.pdf)
- Model cards: standardised reporting of intended use, factors, metrics, disaggregated evaluation, ethical considerations and caveats — [Mitchell et al. 2019, arXiv:1810.03993](https://arxiv.org/abs/1810.03993). Datasheets for datasets: motivation, composition, collection, preprocessing, uses, distribution, maintenance — [Gebru et al., arXiv:1803.09010](https://arxiv.org/abs/1803.09010) (primary texts, not re-fetched)
- California CPPA ADMT: pre-use notice, opt-out or appeal and access rights; human review must be real, not nominal — [Littler](https://www.littler.com/news-analysis/asap/californias-automated-decisionmaking-technology-regulations-seven-steps); [Akin Gump](https://www.akingump.com/en/insights/alerts/new-california-regulations-regarding-employer-use-of-automated-decision-making-technology-compliance-required-by-january-1-2027)

### Inferences (STAS artefacts to produce)
| Artefact | Content specific to STAS | Difficulty | Area |
|---|---|---|---|
| Model card per release | Intended use (advisory, team-fit simulation; *not* individual performance), validity evidence (Section 1), disaggregated impact ratios, known biases (remote, part-time, language), Monte Carlo seed/CI semantics, Claude model ID (`claude-sonnet-4-20250514`) and extraction reliability | M | `docs/`, release CI |
| Datasheet for telemetry | Sources (GitHub/Slack/Jira), coverage gaps by role and location, retention, leave masking, edge-weight definitions, Avro schema versions | M | `pipelines/`, `docs/` |
| Annex IV technical documentation | System architecture, the math (`docs/math/closeness_centrality.tex`), GDS vs NetworkX threshold, data governance, testing, oversight design, post-market plan | H | `docs/`, ADRs |
| Risk register (Art. 9) | Hazards: proxy discrimination, Goodhart, re-identification, automation bias, extractor hallucination; mitigation, residual risk and owner for each | M | `docs/runbook.md` |
| Decision log (Art. 12/26) | Each simulation: requester (Clerk user), team snapshot ID, candidate profile hash, extractor model + prompt version, seed, outputs, and what the human decided and why; keep ≥6 months, immutable | M | `apps/api` simulation router, Postgres/Neo4j audit table |
| Explanation view (Art. 86 / GDPR 15/22) | Per candidate: which simulated edges drove Δcloseness, sensitivity to assumptions, CI width, what data was *not* considered | M–H | `apps/web` simulator |
| Contest / appeal flow | Candidate or employee can request human review, correct their profile and add context; SLA plus logging | M | new API route + UI |
| Human-oversight UX | Mandatory acknowledgement of limitations, no default ranking, require free-text rationale when the decision aligns with or departs from STAS, automation-bias warnings | L–M | `apps/web` |
| Post-market monitoring | Drift in score distributions, impact ratios per quarter, outcome tracking (validation refresh), serious-incident procedure | M | Airflow DAG + admin dashboard |

### Gaps
- Harmonised CEN-CENELEC JTC 21 standards for high-risk AI (risk management, QMS, logging) were not checked. Their availability shapes how conformity is shown.
- Whether STAS's *customers* or STAS itself is the "provider" depends on deployment model (SaaS vs self-hosted, white-labelling). Not analysed.

---

## 6. Concrete product features that would meet these obligations

### Takeaway
Most obligations map to a small set of buildable features: a bias-audit module, a validation/backtest harness, governance controls on telemetry (consent and notice, opt-out, aggregation thresholds, leave masking), decision logs with explanations and contestability, and admin hardening. Several of these also close an existing security gap: `/admin/*` is currently unauthenticated per CLAUDE.md.

### Cited Findings
- LL144 requires published bias-audit summaries with impact ratios by sex, race/ethnicity and intersectional categories, plus candidate notice — [NYC DCWP rule](https://rules.cityofnewyork.us/rule/automated-employment-decision-tools-updated/) (primary text, not re-fetched); [NY OSC audit](https://www.osc.ny.gov/state-agencies/audits/2025/12/02/enforcement-local-law-144-automated-employment-decision-tools)
- Illinois requires notice to applicants and employees when AI is used in covered decisions — [SHRM](https://shrm.org/topics-tools/tools/express-requests/illinois-amends-the-human-rights-act-to-limit-the-use-of-predict)
- AI Act Art. 26(7) requires informing workers' representatives before workplace deployment. BetrVG § 87(1) No. 6 requires co-determination — [EUR-Lex](https://eur-lex.europa.eu/eli/reg/2024/1689/oj) (not re-fetched); [CMS](https://cms.law/en/deu/legal-updates/it-mitbestimmung-und-ki)
- Mexico LFPDPPP: right to object to significant automated decisions — [Hogan Lovells](https://www.hoganlovells.com/es/publications/mexicos-new-federal-data-protection-law-what-it-means-for-companies)
- The Omnibus extends the legal basis for processing special-category data for bias detection, subject to strict necessity — [Gibson Dunn](https://www.gibsondunn.com/eu-ai-act-omnibus-agreement-postponed-high-risk-deadlines-and-other-key-changes/)

### Inferences: feature backlog (priority, difficulty, area)
1. **Bias-audit dashboard and exportable LL144-style report** (P0, M; `apps/api/routers/analysis.py`, `apps/web/app/admin`). Shows impact ratios and significance tests per score band and per intersectional category, with small-n warnings and a historical trend. Demographics are stored in a separate, access-controlled store, joined only for audit, and never fed to the model.
2. **Validation harness** (P0, H; new `validation/` package plus Airflow DAG). Covers temporal snapshot replay, a pre-hire-only candidate profile, outcome joins (ramp-up, retention, rating), corrected r and ΔR² over a baseline, and a reliability report (seed variance, snapshot test-retest, extractor ICC). Output feeds the model card automatically.
3. **Telemetry governance layer** (P0, M; `pipelines/kafka`, `graph_rebuild` DAG):
   - per-source and per-channel allow-lists (exclude private DMs and HR or social channels)
   - leave and part-time exposure normalisation
   - no message content stored, only edge metadata; this also supports the emotion-recognition prohibition
   - retention limits
   - employee notice page
   - EU **opt-out/objection** handling: graph nodes kept as anonymous placeholders so team topology is preserved
4. **Aggregation thresholds** (P0, L; API + UI). Hide individual-level centrality and attrition values from line managers. Suppress team views under k members (k≈5, configurable). Default attrition and bus-factor outputs to team aggregates.
5. **Decision log + explanation + contest** (P0 before EU go-live, M–H). An immutable record per simulation and decision, a candidate-facing explanation summary, and an appeal endpoint with a human-review queue.
6. **Human-oversight UX** (P1, L–M). No auto-ranking or auto-reject; disclaimers showing CI width; a required rationale field; an "override" path that is always available.
7. **Candidate notice and consent flows** (P1, L). LL144 (10 business days), Illinois notice, CPPA pre-use notice (2027) and LFPDPPP privacy notice, configurable by jurisdiction.
8. **Extractor fairness tests in CI** (P1, M; `tests/`). Counterfactual CV pairs (name, gender, nationality, career gaps) run against `nlp_agent.py`. Fail CI if extracted skill vectors diverge beyond a threshold.
9. **Works-council / DPIA pack** (P1, M; `docs/`). Pre-filled DPIA, a description of monitoring capability for BetrVG § 87 negotiations, and a template works agreement (Betriebsvereinbarung) covering purpose, data, access and retention.
10. **Admin and security hardening** (P0, L; `apps/api/routers/admin.py`). Authenticate `/admin/*` (seed, DELETE graph, flush Redis), which is a listed known gap. Art. 15 cybersecurity and integrity of logs depend on it.
11. **Prohibited-feature guardrail** (P0, L). A documented and tested ban on emotion or sentiment inference on individual employees' messages.
12. **Post-market monitoring job** (P2, M). Quarterly drift and impact-ratio recomputation, alerts, and an incident runbook entry.

### Gaps
- No market examples were found of ONA or people-analytics vendors publishing LL144 audits for *network-based* tools, which could be used to benchmark report formats.
- The minimum group-size thresholds used by commercial workplace-analytics tools were not verified.
