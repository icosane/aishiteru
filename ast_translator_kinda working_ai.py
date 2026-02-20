#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
from pathlib import Path
import requests

SKIP_FILES = {'brandlogo.ast', 'gamestart.ast'}

class ASTTranslator:
    def __init__(self, jp_folder, en_folder, output_folder):
        self.jp_folder = Path(jp_folder)
        self.en_folder = Path(en_folder)
        self.output_folder = Path(output_folder)
        
    def extract_text_section(self, content):
        """Extract everything between text={ and label={"""
        start_match = re.search(r'^text=\{', content, re.MULTILINE)
        if not start_match:
            return None, None, None
        
        start_pos = start_match.end()
        
        label_match = re.search(r'^label=\{', content[start_pos:], re.MULTILINE)
        if not label_match:
            return None, None, None
        
        end_pos = start_pos + label_match.start()
        text_content = content[start_pos:end_pos]
        
        return text_content, start_pos, end_pos
    
    def parse_lines(self, text_content):
        """Parse individual [number]={...} blocks using regex split"""
        lines = {}
        
        # Split by line markers: [N]={
        parts = re.split(r'(\[\d+\]=\{)', text_content)
        
        # parts[0] is empty or preamble, then [marker, content, marker, content, ...]
        i = 1
        while i < len(parts) - 1:
            marker = parts[i]  # e.g., "[1]={"
            content = parts[i + 1]
            
            # Extract line number
            num_match = re.match(r'\[(\d+)\]=\{', marker)
            if not num_match:
                i += 2
                continue
            line_num = int(num_match.group(1))
            
            # Find the closing }, for this block
            # Count braces properly, accounting for nested structures
            brace_count = 1
            in_string = False
            end_pos = 0
            
            for idx, char in enumerate(content):
                if char == '"' and (idx == 0 or content[idx-1] != '\\'):
                    in_string = not in_string
                elif not in_string:
                    if char == '{':
                        brace_count += 1
                    elif char == '}':
                        brace_count -= 1
                        if brace_count == 0:
                            # Look for the closing },\n
                            rest = content[idx:]
                            close_match = re.match(r'\}\s*,\s*\n', rest)
                            if close_match:
                                end_pos = idx + close_match.end()
                            else:
                                # Fallback: just take to next },
                                close_match = re.search(r'\},', rest)
                                if close_match:
                                    end_pos = idx + close_match.end()
                            break
            
            if end_pos > 0:
                lines[line_num] = content[:end_pos]
            
            i += 2
        
        return lines
    
    def extract_voice(self, line_content):
        """Extract voice data (file, ch) from a line"""
        # Match: vo={ {"vo",file="xxx",ch="yyy" } }
        match = re.search(r'file\s*=\s*"([^"]+)"', line_content)
        if match:
            return match.group(1)
        return None
    
    def extract_name_jp(self, line_content):
        """Extract name from Japanese: name={name="肇"}"""
        match = re.search(r'name=\s*\{\s*name="([^"]+)"\s*\}', line_content)
        return match.group(1) if match else None
    
    def extract_name_en(self, line_content):
        """Extract name from English: name={"name",name="Hajime"}"""
        match = re.search(r'name=\s*\{\s*"name"\s*,\s*name="([^"]+)"\s*\}', line_content)
        return match.group(1) if match else None
    
    def extract_text_jp(self, line_content):
        """Extract text from Japanese: ja={ { "text", }, }"""
        # Match ja={ { "text", }, } with proper handling of nested braces
        match = re.search(r'ja=\s*\{\s*\{\s*"((?:[^"\\]|\\.)*)"\s*,\s*\}\s*,\s*\}', line_content, re.DOTALL)
        if match:
            text = match.group(1)
            return text.replace('\\n', '\n')
        return None
    
    def extract_text_en(self, content):
        # Find all quoted strings inside text blocks
        matches = re.findall(r'"((?:[^"\\]|\\.)*)"', content, re.DOTALL)

        if not matches:
            return None

        # We want the LAST meaningful string (text line)
        for text in reversed(matches):
            if text.strip():
                return text.replace('\\n', '\n')

        return None

    
    def build_output_line(self, jp_line, en_line):
        """Build output: Japanese structure with English name/text"""
        output = jp_line
        
        # Replace name: name={name="..."} with English name
        en_name = self.extract_name_en(en_line)
        if en_name:
            output = re.sub(
                r'name=\s*\{\s*name="[^"]*"\s*\}',
                f'name={{name="{en_name}"}}',
                output
            )
        
        # Replace text in ja={{{"...",},}} structure
        en_text = self.extract_text_en(en_line)
        if en_text:
            # Escape for insertion
            en_text_escaped = en_text.replace('\\', '\\\\').replace('"', '\\"')
            # Replace the entire ja={{{"...",},}} block
            output = re.sub(
                r'ja=\s*\{\s*\{\s*"(?:[^"\\]|\\.)*"\s*,\s*\}\s*,\s*\}',
                f'ja={{\n{{\n"{en_text_escaped}",\n}},\n}}',
                output,
                flags=re.DOTALL
            )
        
        return output
    
    def match_by_voice(self, jp_lines, en_lines):
        matched = {}
        unmatched = []
        used_en = set()

        en_voice_map = {}
        for en_num, en_content in en_lines.items():
            voice = self.extract_voice(en_content)
            if voice:
                en_voice_map[voice] = (en_num, en_content)

        for jp_num, jp_content in jp_lines.items():
            voice = self.extract_voice(jp_content)
            if voice and voice in en_voice_map:
                en_num, en_content = en_voice_map[voice]
                matched[jp_num] = {'en_num': en_num, 'en_content': en_content}
                used_en.add(en_num)
            else:
                unmatched.append(jp_num)

        return matched, unmatched, used_en

    def select_with_ollama(self, jp_text, candidates):
        """
        Ask Ollama to pick the best matching candidate.
        Returns index (0-based) or None.
        """

        prompt = f"""Japanese line:
    {jp_text}

    Here are 10 possible English lines:

    """

        for i, (_, _, _, en_text) in enumerate(candidates, 1):
            clean = en_text.replace("\n", " ")
            prompt += f"{i}. {clean}\n"

        prompt += "\nReply with ONLY the number of the best matching English line. If none match, reply 0. /no_think"

        try:
            response = requests.post(
                "http://localhost:11434/api/generate",
                json={
                    "model": "qwen3:4b",   # change if needed
                    "prompt": prompt,
                    "stream": False,
                    "options": {
                        "temperature": 0.1
                    }
                },
                timeout=60
            )

            result = response.json()["response"].strip()

            # Extract first number found
            match = re.search(r'\d+', result)
            if match:
                num = int(match.group())
                if 1 <= num <= len(candidates):
                    return num - 1
                elif num == 0:
                    return None

        except Exception as e:
            print(f"  ⚠ Ollama error: {e}")

        return None

    
    def interactive_selection(self, jp_lines, en_lines, unmatched_jp, used_en):
        translations = {}

        if not unmatched_jp:
            return translations, False

        print(f"\n{'='*60}")
        print(f"Manual selection: {len(unmatched_jp)} lines")
        print(f"{'='*60}")

        en_sorted_nums = sorted(en_lines.keys())
        en_set = set(en_sorted_nums)
        window_size = 10

        for idx, jp_num in enumerate(unmatched_jp):

            jp_content = jp_lines[jp_num]
            jp_text = self.extract_text_jp(jp_content)
            jp_name = self.extract_name_jp(jp_content)

            print(f"\n[{idx+1}/{len(unmatched_jp)}] JP Line {jp_num}")
            print(f"  Name: {jp_name or 'N/A'}")
            print(f"  Text: {(jp_text[:80] + '...') if jp_text and len(jp_text) > 80 else jp_text}")

            # ✅ USE JP LINE NUMBER DIRECTLY
            start_line = jp_num
            end_line = jp_num + window_size - 1

            candidates = []

            for en_num in range(start_line, end_line + 1):

                if en_num not in en_set:
                    continue

                if en_num in used_en:
                    continue

                en_content = en_lines[en_num]
                en_text = self.extract_text_en(en_content)
                en_name = self.extract_name_en(en_content)

                if not en_text:
                    continue

                candidates.append((en_num, en_content, en_name, en_text))

            if not candidates:
                print("  No valid EN candidates - keeping Japanese")
                translations[jp_num] = None
                continue

            print(f"\n  Candidates (EN lines {start_line}-{end_line}):")

            for i, (en_num, _, en_name, en_text) in enumerate(candidates):
                preview = en_text.replace("\n", " ")
                if len(preview) > 70:
                    preview = preview[:70] + "..."
                print(f"    [{i+1}] EN Line {en_num}: {en_name or 'N/A'}")
                print(f"        {preview}")
            
            if jp_text and candidates:
                ai_choice = self.select_with_ollama(jp_text, candidates)

                if ai_choice is not None:
                    en_num, en_content, _, _ = candidates[ai_choice]
                    translations[jp_num] = en_content
                    used_en.add(en_num)

                    print(f"Ollama selected EN Line {en_num}")
                    continue

            while True:
                try:
                    choice = input(f"\n  Select (1-{len(candidates)}, s=skip, q=quit): ").strip().lower()
                except EOFError:
                    choice = 's'

                if choice == 'q':
                    return translations, True

                elif choice == 's':
                    translations[jp_num] = None
                    print("  → Keeping Japanese")
                    break

                elif choice.isdigit():
                    choice = int(choice)
                    if 1 <= choice <= len(candidates):
                        en_num, en_content, _, _ = candidates[choice - 1]
                        translations[jp_num] = en_content
                        used_en.add(en_num)
                        print(f"  → Selected EN line {en_num}")
                        break

                print("  Invalid choice")

        return translations, False

    
    def process_file(self, jp_file):
        """Process a single file"""
        print(f"\n{'='*60}")
        print(f"Processing: {jp_file.name}")
        print(f"{'='*60}")
        
        if jp_file.name in SKIP_FILES:
            print("  ⊘ Skipping (in skip list)")
            return True
        
        # Read files
        try:
            with open(jp_file, 'r', encoding='utf-8') as f:
                jp_content = f.read()
            print(f"  ✓ Read JP ({len(jp_content)} chars)")
        except Exception as e:
            print(f"  ✗ Error reading JP: {e}")
            return False
        
        en_file = self.en_folder / jp_file.name
        if not en_file.exists():
            en_files = list(self.en_folder.glob(f"{jp_file.stem}.*"))
            if en_files:
                en_file = en_files[0]
            else:
                print(f"  ⊘ No EN file found")
                return True
        
        try:
            with open(en_file, 'r', encoding='utf-8') as f:
                en_content = f.read()
            print(f"  ✓ Read EN ({len(en_content)} chars)")
        except Exception as e:
            print(f"  ✗ Error reading EN: {e}")
            return False
        
        # Extract text sections
        jp_text, jp_start, jp_end = self.extract_text_section(jp_content)
        en_text, en_start, en_end = self.extract_text_section(en_content)
        
        if not jp_text or not en_text:
            print(f"  ⊘ No text section found")
            return True
        
        # Parse lines
        jp_lines = self.parse_lines(jp_text)
        en_lines = self.parse_lines(en_text)
        
        if not jp_lines or not en_lines:
            print(f"  ⊘ No lines parsed")
            # Debug: show first 500 chars of text section
            print(f"  Debug JP text start: {jp_text[:500]}")
            return True
        
        print(f"  JP lines: {len(jp_lines)}")
        print(f"  EN lines: {len(en_lines)}")
        
        # Debug output
        print("\n  Debug - First 5 JP lines:")
        for i in range(1, 6):
            if i in jp_lines:
                jp_text_sample = self.extract_text_jp(jp_lines[i])
                jp_voice = self.extract_voice(jp_lines[i])
                jp_name = self.extract_name_jp(jp_lines[i])
                print(f"    Line {i}: name={jp_name}, voice={jp_voice}")
                print(f"           text={jp_text_sample[:50] if jp_text_sample else 'N/A'}...")
        
        print("\n  Debug - First 5 EN lines:")
        for i in range(1, 6):
            if i in en_lines:
                en_text_sample = self.extract_text_en(en_lines[i])
                en_voice = self.extract_voice(en_lines[i])
                en_name = self.extract_name_en(en_lines[i])
                print(f"    Line {i}: name={en_name}, voice={en_voice}")
                print(f"           text={en_text_sample[:50] if en_text_sample else 'N/A'}...")
        
        # Match by voice
        print("\n  → Matching by voice...")
        matched, unmatched, used_en = self.match_by_voice(jp_lines, en_lines)
        print(f"  ✓ Auto-matched by VO: {len(matched)}")
        print(f"  ⚠ Unmatched (no VO): {len(unmatched)}")
        
        # Manual selection
        all_trans = matched.copy()
        quit_flag = False
        
        if unmatched:
            manual_translation, aborted = self.interactive_selection(jp_lines, en_lines, unmatched,used_en)
            for jp_num, en_content in manual_translations.items():
                if en_content is not None:
                    all_trans[jp_num] = en_content
        
        if quit_flag:
            print("\n  ⚠ Quit by user")
        
        # Build output
        print("\n  → Building output...")
        new_text = "text={\n"
        
        for jp_num in sorted(jp_lines.keys()):
            jp_line = jp_lines[jp_num]
            
            if jp_num in all_trans and all_trans[jp_num] is not None:
                en_line = all_trans[jp_num]
                # Ensure we're working with strings
                if isinstance(jp_line, str) and isinstance(en_line, str):
                    new_line = self.build_output_line(jp_line, en_line)
                    new_text += new_line + "\n"
                else:
                    # Fallback: keep original
                    new_text += jp_line + "\n"
            else:
                new_text += jp_line + "\n"
        
        new_text += "},\n"
        
        # Combine and write
        new_content = jp_content[:jp_start] + new_text + jp_content[jp_end:]
        
        output_file = self.output_folder / jp_file.name
        try:
            with open(output_file, 'w', encoding='utf-8') as f:
                f.write(new_content)
            print(f"  ✓ Saved: {output_file}")
            return True
        except Exception as e:
            print(f"  ✗ Error writing: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def process_all(self):
        """Process all files"""
        self.output_folder.mkdir(parents=True, exist_ok=True)
        
        jp_files = list(self.jp_folder.glob('*.ast')) or list(self.jp_folder.glob('*.txt'))
        if not jp_files:
            print(f"✗ No files in {self.jp_folder}")
            return
        
        print(f"\nFound {len(jp_files)} files")
        print(f"Skipping: {SKIP_FILES}")
        
        success = 0
        for i, jp_file in enumerate(jp_files, 1):
            print(f"\n[{i}/{len(jp_files)}]", end=" ")
            try:
                if self.process_file(jp_file):
                    success += 1
            except KeyboardInterrupt:
                print(f"\n\n⚠ Interrupted")
                break
            except Exception as e:
                print(f"  ✗ Error: {e}")
                import traceback
                traceback.print_exc()
        
        print(f"\n{'='*60}")
        print(f"Done! {success}/{len(jp_files)} files")
        print(f"Output: {self.output_folder}")
        print(f"{'='*60}\n")


def main():
    JP_FOLDER = "./jp_scripts"
    EN_FOLDER = "./en_scripts"
    OUTPUT_FOLDER = "./translated"
    
    print("AST File Translator")
    print("="*60)
    
    if not os.path.exists(JP_FOLDER) or not os.path.exists(EN_FOLDER):
        print(f"Error: Folders not found!")
        return
    
    translator = ASTTranslator(JP_FOLDER, EN_FOLDER, OUTPUT_FOLDER)
    translator.process_all()


if __name__ == "__main__":
    main()