#!/usr/bin/env python3
import json
import os
import re
from pathlib import Path

def load_harness_results(job_folder):
    """
    Loads result.json from a specific job folder and builds a mapping of
    task_name to its evaluation score.
    Returns: dict mapping task_name -> score (float)
    """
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
                    # Extract just the task name before the double underscore
                    task_name = task_id.split('__')[0]
                    # Take the max score if a task was run multiple times
                    if task_name not in results_map or score > results_map[task_name]:
                        results_map[task_name] = score
                        
    except Exception as e:
        print(f"Error parsing {result_file}: {e}")

    return results_map

def find_matching_job(jobs_dir, run_folder_name):
    # e.g., run_folder_name: "2026-12-04--20-27--starter_inkling_50"
    # match prefix: "2026-12-04__20-27"
    parts = run_folder_name.split('--')
    if len(parts) >= 2:
        date_part = parts[0]
        time_part = parts[1]
        job_prefix = f"{date_part}__{time_part}"
        
        jobs_path = Path(jobs_dir)
        for job_folder in jobs_path.iterdir():
            if job_folder.is_dir() and job_folder.name.startswith(job_prefix):
                return job_folder
    return None

def process_all_runs(runs_dir, jobs_dir):
    runs_path = Path(runs_dir)
    if not runs_path.exists():
        print(f"Runs directory {runs_dir} does not exist.")
        return

    updated_count = 0
    not_found_count = 0

    for run_folder in runs_path.iterdir():
        if not run_folder.is_dir():
            continue
            
        job_folder = find_matching_job(jobs_dir, run_folder.name)
        if not job_folder:
            print(f"Warning: Could not find matching job for run folder {run_folder.name}")
            continue
            
        results_map = load_harness_results(job_folder)
        if not results_map:
            print(f"Warning: No valid result.json found in {job_folder.name}")
            continue
            
        for md_file in run_folder.glob("*.md"):
            if md_file.name == 'index.md':
                continue
                
            try:
                with open(md_file, 'r', encoding='utf-8', errors='replace') as f:
                    content = f.read()
                
                # Extract task name from the header
                task_match = re.search(r"# Run Report:\s*(.*)", content)
                if not task_match:
                    continue
                task_name = task_match.group(1).strip()
                
                # Extract current status
                status_match = re.search(r"- \*\*Status:\*\*\s*`?([^\n`]+)`?", content)
                current_status = status_match.group(1).strip() if status_match else ""
                
                # We need to strip off the old "(Score: X.X)" if it's there so we can reset it properly
                clean_status = re.sub(r"\s*\(Score:\s*[0-9.]+\)", "", current_status)
                # also if it was changed to "success" or "failed" by my previous script but was originally success,
                # let's just make it success again and re-evaluate
                if clean_status == "failed" and "error" not in clean_status:
                    # In my previous script, I changed "success" to "failed" if score was 0.0.
                    # We should probably treat "failed" as "success" (meaning execution completed without crashing) 
                    # and let the score determine if it's a success or failure overall.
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
                    
                    # Replace the status line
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
                        # print(f"Updated {md_file.name} ({task_name}) -> {new_status}")
                else:
                    not_found_count += 1
                    
            except Exception as e:
                print(f"Error processing {md_file}: {e}")

    print(f"\nFinished syncing logs.")
    print(f"Updated {updated_count} files.")
    print(f"Could not find harness results for {not_found_count} log files.")

if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    jobs_dir = project_root / "jobs"
    runs_dir = project_root / "experiment" / ".okf" / "runs"
    
    print("Running correct mapping sync...")
    process_all_runs(runs_dir, jobs_dir)
