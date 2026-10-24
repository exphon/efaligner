#!/usr/bin/env python3

"""
Command-line usage:
  python align.py [options] wave_file transcript_file output_file
  where options may include:
    -r sampling_rate -- override which sample rate model to use, one of 8000, 11025, and 16000
    -s start_time    -- start of portion of wavfile to align (in seconds, default 0)
    -e end_time      -- end of portion of wavfile to align (in seconds, default to end)

You can also import this file as a module and use the functions directly.
"""

import os
import sys
import getopt
import wave
import re
from pathlib import Path
from collections import OrderedDict

# Global variable to track skipped words when preparing the MLF
skipped_words = []


def generate_pronunciation(word):
    """Generate an ARPABET pronunciation for a word using g2p-en."""
    try:
        from g2p_en import G2p

        g2p = G2p()
        phones = g2p(word)
        # g2p-en can emit punctuation or spaces; keep alphanumeric tokens and stress digits
        arpabet_tokens = []
        for token in phones:
            token = token.strip()
            if not token:
                continue
            if token.isalnum() or token in {"0", "1", "2"}:
                arpabet_tokens.append(token)
        if not arpabet_tokens:
            return None
        return " ".join(arpabet_tokens)
    except Exception as exc:  # pragma: no cover - defensive fallback
        print(f"Warning: Could not generate pronunciation for '{word}': {exc}")
        return None


def save_to_dict_local(word, pronunciation):
    """Append a word/pronunciation pair to dict.local if it is not present already."""
    script_dir = Path(__file__).parent
    dict_local_path = script_dir / "dict.local"

    if dict_local_path.exists():
        with open(dict_local_path, "r", encoding="utf-8") as handle:
            existing_words = {
                line.split()[0]
                for line in handle
                if line.strip() and not line.startswith("#")
            }
        if word in existing_words:
            return False

    with open(dict_local_path, "a", encoding="utf-8") as handle:
        if handle.tell() == 0:
            handle.write("# Auto-generated pronunciations for missing words\n")
        handle.write(f"{word} {pronunciation}\n")
    return True


def _base_form(token):
    """Return the base form of a dictionary token (strip any HTK variant suffix)."""
    return re.sub(r"\(\d+\)$", "", token)


def _next_variant_token(base, existing_tokens):
    """Return a new variant token for *base* that does not clash with existing tokens."""
    indices = []
    for token in existing_tokens:
        match = re.search(r"\((\d+)\)$", token)
        if match:
            indices.append(int(match.group(1)))
    next_index = (max(indices) + 1) if indices else 2
    candidate = f"{base}({next_index})"
    while candidate in existing_tokens:
        next_index += 1
        candidate = f"{base}({next_index})"
    return candidate


def merge_dictionaries(base_dict_path, dict_local_path, output_dict_path):
    """Merge the base dictionary with dict.local and add optional sp variants."""
    entries = OrderedDict()

    def add_entry(token, phones, replace=False):
        if replace and token in entries:
            entries[token] = []
        if token not in entries:
            entries[token] = []
        entries[token].append(phones)

    def read_dict(path, replace=False):
        if not path.exists():
            return False
        cleared = set()
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                parts = stripped.split(maxsplit=1)
                if len(parts) != 2:
                    continue
                token, phones = parts
                do_replace = False
                if replace and token not in cleared:
                    do_replace = True
                    cleared.add(token)
                add_entry(token, phones, replace=do_replace)
        return True

    read_dict(base_dict_path, replace=False)
    has_local_entries = read_dict(dict_local_path, replace=True)

    with open(output_dict_path, "w", encoding="utf-8") as handle:
        for token, phones_list in entries.items():
            if not phones_list:
                continue
            has_sp_variant = any(ph.rstrip().endswith(" sp") for ph in phones_list)
            for phones in phones_list:
                handle.write(f"{token} {phones}\n")
            if token in {"sil", "sp"}:
                continue
            if not has_sp_variant:
                template_phones = phones_list[0].rstrip()
                handle.write(f"{token} {template_phones} sp\n")

    if has_local_entries and dict_local_path.exists():
        print(f"Merged {dict_local_path} into dictionary")


def prep_wav(orig_wav, out_wav, sr_override, wave_start, wave_end):
    """Resample (and optionally trim) the input wav file into ./tmp/sound.wav."""
    global sr_models

    if os.path.exists(out_wav) and False:
        with wave.open(out_wav, "r") as handle:
            sr_existing = handle.getframerate()
        print("Already re-sampled the wav file to " + str(sr_existing))
        return sr_existing

    with wave.open(orig_wav, "r") as handle:
        source_sr = handle.getframerate()

    sox_options = ""
    if float(wave_start) != 0.0 or wave_end is not None:
        sox_options += " trim " + wave_start
        if wave_end is not None:
            sox_options += " " + str(float(wave_end) - float(wave_start))

    needs_resample = (
        (sr_models is not None and source_sr not in sr_models)
        or (sr_override is not None and source_sr != sr_override)
        or sox_options != ""
    )

    if needs_resample:
        target_sr = sr_override if sr_override is not None else 16000
        print(
            "Resampling wav file from "
            + str(source_sr)
            + " to "
            + str(target_sr)
            + sox_options
            + "..."
        )
        os.system(
            "sox "
            + f'"{orig_wav}" "{out_wav}" rate -v {target_sr}'
            + sox_options
        )
        return target_sr

    os.system(f'cp -f "{orig_wav}" "{out_wav}"')
    return source_sr


def _read_text_any_encoding(path):
    """Return the file contents, trying a range of encodings."""
    encodings = [
        "utf-8",
        "utf-16",
        "utf-16le",
        "utf-16be",
        "latin-1",
        "cp1252",
    ]
    with open(path, "rb") as handle:
        data = handle.read()
    for encoding in encodings:
        try:
            text = data.decode(encoding)
            if text and text[0] == "\ufeff":
                text = text[1:]
            return text
        except Exception:
            continue
    try:
        text = data.decode("utf-8", errors="replace")
        if text and text[0] == "\ufeff":
            text = text[1:]
        return text
    except Exception:
        return ""


def prep_mlf(trsfile, mlffile, word_dictionary, surround, between):
    """Create the temporary MLF file from the transcript."""
    global skipped_words
    skipped_words = []

    with open(word_dictionary, "r", encoding="utf-8") as handle:
        dictionary_words = {
            line.split()[0]
            for line in handle
            if line.strip() and not line.startswith("#")
        }

    content = _read_text_any_encoding(trsfile)
    lines = content.splitlines()

    words = []
    if surround is not None:
        words.extend(surround.split(","))

    hyphen_pattern = re.compile(r"([A-Z]+)-([A-Z]+)")

    for line in lines:
        txt = line.replace("\n", "")
        txt = (
            txt.replace("{breath}", "{BR}")
            .replace("&lt;noise&gt;", "{NS}")
            .replace("{laugh}", "{LG}")
            .replace("{laughter}", "{LG}")
            .replace("{cough}", "{CG}")
            .replace("{lipsmack}", "{LS}")
        )

        for punctuation in [
            ",",
            ".",
            ":",
            ";",
            "!",
            "?",
            '"',
            "%",
            "(",
            ")",
            "--",
            "---",
        ]:
            txt = txt.replace(punctuation, "")

        txt = txt.upper()
        txt = re.sub(hyphen_pattern, r"\1 \2", txt)
        for word in txt.split():
            if word in dictionary_words:
                words.append(word)
                if between is not None:
                    words.append(between)
            else:
                print("SKIPPING WORD", word)
                skipped_words.append(word)

    if between is not None and words and words[-1] == between:
        words.pop()

    if surround is not None:
        words.extend(surround.split(","))

    write_input_mlf(mlffile, words)


def write_input_mlf(mlffile, words):
    with open(mlffile, "w", encoding="utf-8") as handle:
        handle.write('#!MLF!#\n')
        handle.write('"*/tmp.lab"\n')
        for word in words:
            handle.write(word + "\n")
        handle.write('.\n')


def read_aligned_mlf(mlffile, sample_rate, wave_start):
    """Parse the alignment MLF and return structured word/phone timings."""
    with open(mlffile, "r", encoding="utf-8") as handle:
        lines = [line.rstrip() for line in handle]

    if len(lines) < 3:
        raise ValueError("Alignment did not complete successfully.")

    results = []
    current_word = None
    index = 2
    while lines[index] != '.':
        parts = lines[index].split()
        if len(parts) == 5:
            if current_word is not None and len(current_word) > 1:
                results.append(current_word)
            current_word = [parts[4]]
        if current_word is None:
            current_word = ["<unknown>"]

        phone_label = parts[2]
        if sample_rate == 11025:
            start = (
                (float(parts[0]) / 10000000.0 + 0.0125)
                * (11000.0 / 11025.0)
            )
            end = (
                (float(parts[1]) / 10000000.0 + 0.0125)
                * (11000.0 / 11025.0)
            )
        else:
            start = float(parts[0]) / 10000000.0 + 0.0125
            end = float(parts[1]) / 10000000.0 + 0.0125

        if end > start:
            current_word.append([phone_label, start + wave_start, end + wave_start])

        index += 1

    if current_word is not None and len(current_word) > 1:
        results.append(current_word)

    processed = []
    for entry in results:
        label = entry[0]
        phones = entry[1:]
        if not phones:
            continue

        if label in {"sil", "sp"}:
            processed.append(["sil", *phones])
            continue

        last_phone = phones[-1][0]
        if last_phone in {"sil", "sp"}:
            silence_phone = phones.pop()
            if phones:
                processed.append([label, *phones])
            processed.append(["sil", silence_phone])
        else:
            processed.append([label, *phones])

    return processed


def write_textgrid(outfile, word_alignments):
    """Write Praat TextGrid with phone and word tiers."""
    phones = []
    words = []

    for entry in word_alignments:
        label = entry[0]
        phone_segments = entry[1:]
        if not phone_segments:
            continue
        start = phone_segments[0][1]
        end = phone_segments[-1][2]
        words.append([label, start, end])
        for phone_label, phone_start, phone_end in phone_segments:
            phones.append([phone_label, phone_start, phone_end])

    if not phones:
        raise ValueError("No phone segments found in alignment.")

    phones.sort(key=lambda segment: segment[1])
    words.sort(key=lambda segment: segment[1])

    xmin = phones[0][1]
    xmax = phones[-1][2]

    with open(outfile, "w", encoding="utf-8") as handle:
        handle.write('File type = "ooTextFile short"\n')
        handle.write('"TextGrid"\n')
        handle.write('\n')
        handle.write(f"{xmin}\n")
        handle.write(f"{xmax}\n")
        handle.write('<exists>\n')
        handle.write('2\n')

        handle.write('"IntervalTier"\n')
        handle.write('"phone"\n')
        handle.write(f"{xmin}\n")
        handle.write(f"{xmax}\n")
        handle.write(f"{len(phones)}\n")
        for phone_label, phone_start, phone_end in phones:
            handle.write(f"{phone_start}\n")
            handle.write(f"{phone_end}\n")
            handle.write(f'"{phone_label}"\n')

        handle.write('"IntervalTier"\n')
        handle.write('"word"\n')
        handle.write(f"{xmin}\n")
        handle.write(f"{xmax}\n")
        handle.write(f"{len(words)}\n")
        for label, start, end in words:
            handle.write(f"{start}\n")
            handle.write(f"{end}\n")
            handle.write(f'"{label}"\n')


def prep_working_directory():
    os.system("rm -r -f ./tmp")
    os.system("mkdir ./tmp")


def prep_scp(wavfile):
    with open("./tmp/codetr.scp", "w", encoding="utf-8") as handle:
        handle.write(f"{wavfile} ./tmp/tmp.mfc\n")
    with open("./tmp/test.scp", "w", encoding="utf-8") as handle:
        handle.write("./tmp/tmp.mfc\n")


def create_plp(hcopy_config):
    os.system(f"HCopy -T 1 -C {hcopy_config} -S ./tmp/codetr.scp")


def viterbi(input_mlf, word_dictionary, output_mlf, phoneset, hmmdir):
    os.system(
        "HVite -T 1 -a -m -I "
        + input_mlf
        + " -H "
        + hmmdir
        + "/macros -H "
        + hmmdir
        + "/hmmdefs  -S ./tmp/test.scp -i "
        + output_mlf
        + " -p 0.0 -s 5.0 "
        + word_dictionary
        + " "
        + phoneset
        + " > ./tmp/aligned.results"
    )


def getopt2(name, opts, default=None):
    values = [value for option_name, value in opts if option_name == name]
    if not values:
        return default
    return values[0]


# Backwards compatibility aliases (original camelCase helpers)
writeInputMLF = write_input_mlf
readAlignedMLF = read_aligned_mlf
writeTextGrid = write_textgrid


if __name__ == "__main__":
    try:
        opts, args = getopt.getopt(sys.argv[1:], "r:s:e:p:b:", ["model="])

        if len(args) != 3:
            raise ValueError("Specify wavefile, a transcript file, and an output file!")

        wavfile, trsfile, outfile = args

        sr_override_raw = getopt2("-r", opts, None)
        sr_override = int(sr_override_raw) if sr_override_raw is not None else None
        wave_start = getopt2("-s", opts, "0.0")
        wave_end = getopt2("-e", opts, None)
        surround_token = getopt2("-p", opts, "sil")
        between_token = getopt2("-b", opts, None)

        if surround_token is not None and surround_token.strip() == "":
            surround_token = None
        if between_token is not None and between_token.strip() == "":
            between_token = None

        model_path = getopt2("--model", opts, None)
    except Exception:
        print(__doc__)
        (_type, value, _traceback) = sys.exc_info()
        print(value)
        sys.exit(0)

    hmmsubdir = ""
    sr_models = None
    if model_path is None:
        model_path = os.path.dirname(os.path.abspath(sys.argv[0])) + "/model"
        hmmsubdir = "FROM-SR"
        sr_models = [8000, 11025, 16000]

    if sr_override is not None and sr_models is not None and sr_override not in sr_models:
        raise ValueError("invalid sample rate: not an acoustic model available")

    word_dictionary = "./tmp/dict"
    input_mlf = "./tmp/tmp.mlf"
    output_mlf = "./tmp/aligned.mlf"

    prep_working_directory()

    script_dir = Path(__file__).parent
    base_dict = Path(model_path) / "dict"
    dict_local = script_dir / "dict.local"
    merged_dict = Path(word_dictionary)

    merge_dictionaries(base_dict, dict_local, merged_dict)

    tmpwav = "./tmp/sound.wav"
    sample_rate = prep_wav(wavfile, tmpwav, sr_override, wave_start, wave_end)

    if hmmsubdir == "FROM-SR":
        hmmsubdir = "/" + str(sample_rate)

    prep_mlf(trsfile, input_mlf, word_dictionary, surround_token, between_token)

    if skipped_words:
        print(f"\n{len(skipped_words)} word(s) not found in dictionary.")
        print("Attempting to generate pronunciations automatically...")

        added = 0
        for word in sorted(set(skipped_words)):
            pronunciation = generate_pronunciation(word)
            if pronunciation and save_to_dict_local(word, pronunciation):
                print(f"  ✓ Added to dict.local: {word} → {pronunciation}")
                added += 1

        if added > 0:
            print("\nRe-merging dictionary with optional sp variants...")
            merge_dictionaries(base_dict, dict_local, merged_dict)
            print("Re-run alignment to use the new pronunciations.\n")
            sys.exit(0)

    prep_scp(tmpwav)

    create_plp(model_path + hmmsubdir + "/config")

    print("Running HVite...")
    phones_file = model_path + "/monophones"
    if not os.path.exists(phones_file):
        phones_file = model_path + "/hmmnames"
    viterbi(input_mlf, word_dictionary, output_mlf, phones_file, model_path + hmmsubdir)

    alignments = read_aligned_mlf(output_mlf, sample_rate, float(wave_start))
    write_textgrid(outfile, alignments)
