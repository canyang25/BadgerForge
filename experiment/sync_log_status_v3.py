#!/usr/bin/env python3
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

def load_harness_results(job_folder):
    results_map = {}
    result_file = Path(job_folder) / "result.json"
    
    if not result_file.exists():
        return results_map
        
    try:
        with open(result_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
            
        stats = data.get('stats', {})
        evals = stats.get('evals', {})
        
        for agent_name, agent_data in evals.items():
            reward_stats = agent_data.get('reward_stats', {}).get('reward', {})
            for score_str, tasks in reward_stats.items():
                score = float(score_str)
                for task_id in tasks:
                    task_name = task_id.split('__')[0]
                    if task_name not in results_map or score > results_map[task_name]:
                        results_map[task_name] = score
    except Exception as e:
        pass
    return results_map

def find_matching_job(jobs_dir, run_folder_name):
    # run_folder_name: "2026-12-04--20-27--starter_inkling_50"
    parts = run_folder_name.split('--')
    if len(parts) >= 2:
        date_str = f"{parts[0]} {parts[1]}"
        try:
            run_time = datetime.strptime(date_str, "%Y-%m-%d %H-%M")
        except ValueError:
            return None
            
        best_job = None
        min_diff = timedelta(minutes=60) # Find closest within an hour
        
        for job_folder in Path(jobs_dir).iterdir():
            if not job_folder.is_dir():
                continue
                
            # job folder name: "2026-12-04__20-27-26"
            try:
                job_time = datetime.strptime(job_folder.name, "%Y-%m-%d__%H-%M-%S")
                diff = abs(job_time - run_time)
                if diff < min_diff:
                    min_diff = diff
                    best_job = job_folder
            except ValueError:
                continue
                
        # If the closest job is within 5 minutes, we consider it a match
        if min_diff < timedelta(minutes=5):
            return best_job
    return None

def process_all_runs(runs_dir, jobs_dir):
    runs_path = Path(runs_dir)
    updated_count = 0
    for run_folder in runs_path.iterdir():
        if not run_folder.is_dir():
            continue
            
        job_folder = find_matching_job(jobs_dir, run_folder.name)
        if not job_folder:
            print(f"Warning: Could not find matching job for run folder {run_folder.name}")
            continue
            
        results_map = load_harness_results(job_folder)
        
        for md_file in run_folder.glob("*.md"):
            if md_file.name == 'index.md':
                continue
                
            try:
                with open(md_file, 'r', encoding='utf-8', errors='replace') as f:
                    content = f.read()
                
                task_match = re.search(r"# Run Report:\s*(.*)", content)
                if not task_match:
                    continue
                task_name = task_match.group(1).strip()
                
                status_match = re.search(r"- \*\*Status:\*\*\s*`?([^\n`]+)`?", content)
                current_status = status_match.group(1).strip() if status_match else ""
                
                clean_status = re.sub(r"\s*\(Score:\s*[0-9.]+\)", "", current_status)
                if clean_status == "failed" and "error" not in clean_status:
                    clean_status = "success"
                elif clean_status == "partial success":
                    clean_status = "success"
                
                if task_name in results_map:
                    score = results_map[task_name]
                    if score >= 1.0:
                        new_status = "`success (Score: 1.0)`"
                    elif score > 0:
                        new_status = f"`partial success (Score: {score})`"
                    else:
                        if "error" in clean_status.lower():
                            new_status = f"`{clean_status} (Score: 0.0)`"
                        else:
                            new_status = "`failed (Score: 0.0)`"
                    
                    new_content = re.sub(
                        r"- \*\*Status:\*\*.*", 
                        f"- **Status:** {new_status}", 
                        content,
                        count=1
                    )
                    
                    if content != new_content:
                        with open(md_file, 'w', encoding='utf-8') as f:
                            f.write(new_content)
                        updated_count += 1
                else:
                    pass
                    
            except Exception as e:
                pass

    print(f"Updated {updated_count} files.")

if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    jobs_dir = project_root / "jobs"
    runs_dir = project_root / "experiment" / ".okf" / "runs"
    process_all_runs(runs_dir, jobs_dir)
