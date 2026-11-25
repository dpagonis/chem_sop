import os
import uuid
from datetime import datetime
import difflib
import re

from chemical_safety import chemical

import json
import re
import markdown

# Standard SOP sections (in order)
STANDARD_SOP_SECTIONS_v0 = [
    #'Lab Description',
    'Reagent list',
    'Lab supplies and equipment',
    'Chemicals to prepare',
    'Laboratory setup',
    'Waste streams'
]

STANDARD_SOP_SECTIONS_v1 = [
    #'Lab Description',
    'Reagent list',
    'PHS approval link'
    'Lab supplies and equipment',
    'Chemicals to prepare',
    'Laboratory setup',
    'Waste streams'
]

HEADING_ALIASES = {
    "lab supplies": "Lab supplies and equipment",
}

def normalize_list_indents(text):
    """Scale 2- or 3-space list indentation up to 4-space increments for Python-Markdown."""
    lines = text.splitlines()
    indents = [
        len(m.group(1))
        for line in lines
        if (m := re.match(r"^( +)(?:[-*+]|\d+\.)\s+", line))
    ]
    if not indents:
        return text

    min_indent = min(indents)
    if min_indent in (2, 3):
        out = []
        for line in lines:
            m = re.match(r"^( +)((?:[-*+]|\d+\.)\s+.*)$", line)
            if m:
                level = round(len(m.group(1)) / min_indent)
                line = ("    " * level) + m.group(2)
            out.append(line)
        return "\n".join(out)

    return text

def md_to_html(md_text):
    if not md_text:
        return ""
    normalized = normalize_list_indents(md_text)
    return markdown.markdown(normalized, extensions=["nl2br", "sane_lists"])

def migrate_procedure_chemsopv1(raw_text):  # , sop_id=None, db=None):
    if not raw_text:
        return {sec: "" for sec in STANDARD_SOP_SECTIONS_v0}

    # 1. Check if already migrated to a JSON dict
    try:
        data = json.loads(raw_text)
        if isinstance(data, dict):
            for sec in STANDARD_SOP_SECTIONS_v0:
                data.setdefault(sec, "")
            return data
    except (json.JSONDecodeError, TypeError):
        pass  # Not JSON yet—fall through to Markdown migration

    # 2. Strip top-level H1 (# Title)
    cleaned = re.sub(r"(?m)^#\s+.+$", "", raw_text.strip()).strip()

    # 3. Map lowercase canonical names + legacy aliases
    section_map = {sec.lower(): sec for sec in STANDARD_SOP_SECTIONS_v0}
    section_map.update(HEADING_ALIASES)

    migrated = {"PHS approval link":""}#{sec: "" for sec in STANDARD_SOP_SECTIONS_v0[1:]}
    parts = re.split(r"(?m)^#{2,3}\s+(.+?)\s*$", cleaned)

    preamble = parts[0].strip()


    for i in range(1, len(parts), 2):
        raw_heading = parts[i].strip()
        body_md = parts[i + 1].strip()
        body_html = md_to_html(body_md)

        canonical_key = section_map.get(raw_heading.lower(), raw_heading)

        if "Lab Description" in canonical_key:
            continue

        if canonical_key.lower() == "reagent list":
            reagents = migrated.setdefault(canonical_key, {})
            for line in body_md.splitlines():
                reagent = line.lstrip(" \t-").strip()
                if not reagent:
                    continue
                # TODO: Set each reagent's value (e.g., hazard data, CAS, quantity)
                try:
                    c = chemical(reagent)
                    cid = c.cid
                except:
                    cid = None
                reagents[reagent] = cid
        else:
            body_html = md_to_html(body_md)
            if migrated.get(canonical_key):
                migrated[canonical_key] += "\n" + body_html
            else:
                migrated[canonical_key] = body_html

    # 4. Optional: save migrated JSON back to SQLite immediately
    # if sop_id is not None and db is not None:
    #     cursor = db.cursor()
    #     cursor.execute(
    #         "UPDATE sops SET procedure = ? WHERE sop_id = ?",
    #         (json.dumps(migrated), sop_id),
    #     )
    #     db.commit()

    return migrated

def is_truthy(val):
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "major")
    return bool(val)


def is_unreviewed(val):
    if val is None:
        return True
    if isinstance(val, str):
        return val.strip().lower() in ("", "none", "null")
    return False

# ------------------------------------------------------

def generate_sop_id():
    """Generate a unique SOP ID"""
    return f"SOP-{uuid.uuid4().hex[:8].upper()}"

def get_sop_directory(sop_id, status, course=None):
    """Get the directory path for a specific SOP based on its status"""
    base_dir = 'SOPs'
    
    if status == 'draft':
        # Drafts go in Drafts folder
        return os.path.join(base_dir, 'Drafts', sop_id)
    elif status == 'submitted':
        # Submitted SOPs go in Submitted folder
        return os.path.join(base_dir, 'Submitted', sop_id)
    elif status == 'approved' and course:
        # Approved SOPs go in their course folder
        return os.path.join(base_dir, sanitize_filename(course), sop_id)
    else:
        # Default to base directory with SOP ID
        return os.path.join(base_dir, sop_id)

def sanitize_filename(name):
    """Sanitize a string to be used as a filename"""
    # Replace invalid characters with underscores
    invalid_chars = '<>:"/\\|?*'
    for char in invalid_chars:
        name = name.replace(char, '_')
    return name.strip()

def create_sop_directory(sop_id, status, course=None):
    """Create the directory structure for a SOP based on its status"""
    sop_dir = get_sop_directory(sop_id, status, course)
    os.makedirs(sop_dir, exist_ok=True)
    return sop_dir

def move_sop_directory(sop_id, old_status, new_status, old_course=None, new_course=None):
    """Move a SOP directory from one location to another based on status change"""
    import shutil
    
    old_dir = get_sop_directory(sop_id, old_status, old_course)
    new_dir = get_sop_directory(sop_id, new_status, new_course)
    
    # Only move if directories are different and old directory exists
    if old_dir != new_dir and os.path.exists(old_dir):
        os.makedirs(os.path.dirname(new_dir), exist_ok=True)
        shutil.move(old_dir, new_dir)
    
    return new_dir

def save_sop_file(sop_id, status, course, procedure):
    """Save the current procedure to a markdown file"""
    sop_dir = get_sop_directory(sop_id, status, course)
    os.makedirs(sop_dir, exist_ok=True)
    
    procedure_file = os.path.join(sop_dir, 'procedure.md')
    with open(procedure_file, 'w', encoding='utf-8') as f:
        f.write(procedure or '')
    
    return procedure_file

def save_approved_version(sop_id, course, procedure, status='approved'):
    """Save the approved version of the procedure in the SOP's current directory"""
    sop_dir = get_sop_directory(sop_id, status, course)
    os.makedirs(sop_dir, exist_ok=True)
    
    approved_file = os.path.join(sop_dir, 'approved_procedure.md')
    with open(approved_file, 'w', encoding='utf-8') as f:
        f.write(procedure or '')
    
    return approved_file

def load_approved_procedure(sop_id, course, status='approved'):
    """Load the approved version of the procedure from the SOP's directory"""
    sop_dir = get_sop_directory(sop_id, status, course)
    approved_file = os.path.join(sop_dir, 'approved_procedure.md')
    
    # Try .md first, fall back to .txt for backward compatibility
    if os.path.exists(approved_file):
        with open(approved_file, 'r', encoding='utf-8') as f:
            return f.read()
    
    # Check for legacy .txt file
    legacy_file = os.path.join(sop_dir, 'approved_procedure.txt')
    if os.path.exists(legacy_file):
        with open(legacy_file, 'r', encoding='utf-8') as f:
            return f.read()
    
    return ''

def parse_markdown_sections(markdown_text, title=''):
    """
    Parse markdown text into sections based on ## headings.
    Returns a dictionary with section names as keys and content as values.
    Also includes the title (# heading) if present.
    """
    sections = {}
    
    if not markdown_text:
        # Return empty sections
        return {section: '' for section in STANDARD_SOP_SECTIONS_v0}
    
    lines = markdown_text.split('\n')
    current_section = None
    current_content = []
    
    for line in lines:
        # Check for H1 (title) - extract but don't include in sections
        if line.startswith('# ') and not line.startswith('## '):
            continue
        # Check for H2 (section heading)
        elif line.startswith('## '):
            # Save previous section if any
            if current_section:
                sections[current_section] = '\n'.join(current_content).strip()
            
            # Start new section
            current_section = line[3:].strip()
            current_content = []
        else:
            # Add content to current section
            if current_section:
                current_content.append(line)
    
    # Save last section
    if current_section:
        sections[current_section] = '\n'.join(current_content).strip()
    
    # Ensure all standard sections exist
    for section in STANDARD_SOP_SECTIONS_v0:
        if section not in sections:
            sections[section] = ''
    
    return sections

def build_markdown_from_sections(title, sections):
    """
    Build a complete markdown document from title and sections.
    Title becomes H1, sections become H2 headings.
    """
    lines = []
    
    # Add title as H1
    if title:
        lines.append(f'# {title}')
        lines.append('')
    
    # Add each section as H2
    for section_name in STANDARD_SOP_SECTIONS_v0:
        content = sections.get(section_name, '').strip()
        lines.append(f'## {section_name}')
        lines.append('')
        if content:
            lines.append(content)
        lines.append('')
    
    return '\n'.join(lines)

def generate_diff(old_text, new_text):
    """Generate a unified diff between two texts"""
    old_lines = (old_text or '').splitlines(keepends=True)
    new_lines = (new_text or '').splitlines(keepends=True)
    
    diff = difflib.unified_diff(
        old_lines, 
        new_lines,
        fromfile='Approved Version',
        tofile='Current Draft',
        lineterm=''
    )
    
    return ''.join(diff)

def format_diff_html(old_text, new_text):
    """Generate HTML formatted diff in inline style with +/- and green/red colors"""
    old_lines = (old_text or '').splitlines()
    new_lines = (new_text or '').splitlines()
    
    # Generate unified diff
    diff_lines = list(difflib.unified_diff(old_lines, new_lines, lineterm=''))
    
    if not diff_lines:
        return '<p style="color: #666;">No changes detected</p>'
    
    html_parts = ['<div style="font-family: monospace; font-size: 14px; line-height: 1.5;">']
    
    for line in diff_lines:
        if line.startswith('---') or line.startswith('+++'):
            continue  # Skip file headers
        elif line.startswith('@@'):
            # Context header
            html_parts.append(f'<div style="color: #666; background: #f0f0f0; padding: 5px; margin-top: 10px;">{line}</div>')
        elif line.startswith('-'):
            # Removed line
            escaped = line.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            html_parts.append(f'<div style="background: #fdd; color: #d00; padding: 2px 5px; border-left: 3px solid #d00;">{escaped}</div>')
        elif line.startswith('+'):
            # Added line
            escaped = line.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            html_parts.append(f'<div style="background: #dfd; color: #0a0; padding: 2px 5px; border-left: 3px solid #0a0;">{escaped}</div>')
        else:
            # Context line
            escaped = line.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            html_parts.append(f'<div style="color: #333; padding: 2px 5px;">{escaped}</div>')
    
    html_parts.append('</div>')
    return ''.join(html_parts)
