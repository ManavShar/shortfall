"""Curated drug catalogue for the Shortfall knowledge base.

Groups collect drugs that are commonly short together with the agents that
clinicians reach for when they are. Group membership is only a retrieval hint:
the agents still have to justify every candidate from label evidence.
"""

GROUPS: dict[str, list[str]] = {
    "platinum_oncology": ["cisplatin", "carboplatin", "oxaliplatin"],
    "antimetabolite_oncology": ["methotrexate", "fluorouracil", "gemcitabine"],
    "oral_beta_lactams": [
        "amoxicillin",
        "amoxicillin and clavulanate potassium",
        "penicillin v potassium",
        "cephalexin",
        "cefuroxime axetil",
        "cefdinir",
        "cefadroxil",
    ],
    "macrolides_and_others": ["azithromycin", "clarithromycin", "doxycycline hyclate", "clindamycin hydrochloride"],
    "parenteral_antibiotics": [
        "penicillin g benzathine",
        "cefazolin",
        "ceftriaxone",
        "vancomycin hydrochloride",
        "piperacillin and tazobactam",
    ],
    "anticoagulants": ["heparin sodium", "enoxaparin sodium", "fondaparinux sodium", "dalteparin sodium"],
    "local_anaesthetics": ["lidocaine hydrochloride", "bupivacaine hydrochloride", "ropivacaine hydrochloride"],
    "vasopressors_resus": [
        "epinephrine",
        "norepinephrine bitartrate",
        "vasopressin",
        "phenylephrine hydrochloride",
        "atropine sulfate",
        "sodium bicarbonate",
    ],
    "sedation_analgesia": [
        "dexmedetomidine hydrochloride",
        "propofol",
        "midazolam",
        "lorazepam",
        "fentanyl citrate",
        "morphine sulfate",
        "hydromorphone hydrochloride",
    ],
    "adhd_stimulants": [
        "methylphenidate hydrochloride",
        "dextroamphetamine saccharate, amphetamine aspartate, dextroamphetamine sulfate and amphetamine sulfate",
        "lisdexamfetamine dimesylate",
        "atomoxetine",
        "guanfacine",
    ],
    "glp1_agonists": ["semaglutide", "liraglutide", "dulaglutide", "tirzepatide"],
    "bronchodilators": ["albuterol sulfate", "levalbuterol", "ipratropium bromide"],
    "iv_fluids": ["sodium chloride", "lactated ringer's", "dextrose"],
    "corticosteroids": ["dexamethasone sodium phosphate", "methylprednisolone sodium succinate", "hydrocortisone sodium succinate", "prednisolone"],
    "loop_diuretics": ["furosemide", "bumetanide", "torsemide"],
    "antiemetics": ["ondansetron", "promethazine hydrochloride", "metoclopramide"],
    "electrolytes": ["potassium chloride", "magnesium sulfate", "calcium gluconate"],
}

ALL_DRUGS: list[str] = [d for ds in GROUPS.values() for d in ds]

DRUG_TO_GROUP: dict[str, str] = {d: g for g, ds in GROUPS.items() for d in ds}

# Label sections that matter for substitution decisions, with display names.
LABEL_SECTIONS: dict[str, str] = {
    "boxed_warning": "Boxed warning",
    "indications_and_usage": "Indications and usage",
    "dosage_and_administration": "Dosage and administration",
    "dosage_forms_and_strengths": "Dosage forms and strengths",
    "contraindications": "Contraindications",
    "warnings_and_cautions": "Warnings and precautions",
    "warnings": "Warnings",
    "precautions": "Precautions",
    "drug_interactions": "Drug interactions",
    "use_in_specific_populations": "Use in specific populations",
    "pediatric_use": "Pediatric use",
    "geriatric_use": "Geriatric use",
    "pregnancy": "Pregnancy",
    "how_supplied": "How supplied",
    "storage_and_handling": "Storage and handling",
}
