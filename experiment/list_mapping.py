#!/usr/bin/env python3
from datetime import datetime, timedelta
from pathlib import Path

def find_matching_job(jobs_dir, run_folder_name):
    parts = run_folder_name.split('--')
    if len(parts) >= 2:
        date_str = f"{parts[0]} {parts[1]}"
        try:
            run_time = datetime.strptime(date_str, "%Y-%m-%d %H-%M")
        except ValueError:
            return None
            
        best_job = None
        min_diff = timedelta(minutes=60)
        
        for job_folder in Path(jobs_dir).iterdir():
            if not job_folder.is_dir():
                continue
                
            try:
                job_time = datetime.strptime(job_folder.name, "%Y-%m-%d__%H-%M-%S")
                diff = abs(job_time - run_time)
                if diff < min_diff:
                    min_diff = diff
                    best_job = job_folder
            except ValueError:
                continue
                
        if min_diff < timedelta(minutes=5):
            return best_job.name
    return None

if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    jobs_dir = project_root / "jobs"
    runs_dir = project_root / "experiment" / ".okf" / "runs"
    
    mapping = []
    
    for run_folder in sorted(Path(runs_dir).iterdir()):
        if not run_folder.is_dir():
            continue
            
        job_folder_name = find_matching_job(jobs_dir, run_folder.name)
        if job_folder_name:
            mapping.append(f"{run_folder.name:<40} -> {job_folder_name}")
        else:
            mapping.append(f"{run_folder.name:<40} -> NO MATCH FOUND")
            
    print("\n--- Run Folder to Job Folder Mapping ---")
    for line in mapping:
        print(line)
