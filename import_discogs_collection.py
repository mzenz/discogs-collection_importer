#!/usr/bin/env python3

import csv
import os
import sys
import requests
from typing import Dict, Set
import time
import threading
import argparse

API_BASE_URL = 'https://api.discogs.com'

class RateLimiter:
    """Intelligent rate limiter for Discogs API based on response headers"""

    def __init__(self):
        self.lock = threading.Lock()
        self.last_request_time = 0
        self.rate_limit = 60  # Default to 60 requests per minute for authenticated requests
        self.remaining = 60
        self.used = 0
        self.reset_time = time.time() + 60

    def update_from_headers(self, response: requests.Response):
        """Update rate limit info from response headers"""
        with self.lock:
            self.rate_limit = int(response.headers.get('X-Discogs-Ratelimit', 60))
            self.used = int(response.headers.get('X-Discogs-Ratelimit-Used', 0))
            self.remaining = int(response.headers.get('X-Discogs-Ratelimit-Remaining', 60))

    def wait_if_needed(self, safety_buffer: int = 5):
        """Wait if needed to respect rate limits with safety buffer"""
        with self.lock:
            current_time = time.time()

            # If we're close to the limit, calculate smart wait time
            if self.remaining <= safety_buffer:
                # Calculate time until window resets (60 seconds from first request)
                time_since_last = current_time - self.last_request_time
                if time_since_last < 60:
                    wait_time = 60 - time_since_last + 1  # +1 second buffer
                    print(f"Rate limit nearly exhausted ({self.remaining} remaining). Waiting {wait_time:.1f} seconds...")
                    time.sleep(wait_time)
                    # Reset our tracking after the wait
                    self.remaining = self.rate_limit
                    self.used = 0

            # Update last request time
            self.last_request_time = current_time

    def print_status(self):
        """Print current rate limit status"""
        print(f"Rate limit: {self.used}/{self.rate_limit} used, {self.remaining} remaining")


def load_unique_folders(csv_file: str) -> Set[str]:
    """Load unique folder names from CSV"""
    unique_folders: Set[str] = set()

    try:
        with open(csv_file, 'r', encoding='utf-8') as file:
            reader = csv.DictReader(file)
            for row in reader:
                folder_name = row['CollectionFolder'].strip()
                if folder_name:
                    unique_folders.add(folder_name)
    except FileNotFoundError:
        print(f"Error: CSV file '{csv_file}' not found")
        sys.exit(1)
    except KeyError:
        print("Error: 'CollectionFolder' column not found in CSV")
        sys.exit(1)

    return unique_folders

def create_folder(username: str, folder_name: str, headers: Dict[str, str], rate_limiter: RateLimiter) -> bool:
    """Create a folder via Discogs API"""
    url = f"{API_BASE_URL}/users/{username}/collection/folders"
    data = {"name": folder_name}

    rate_limiter.wait_if_needed()

    try:
        response = requests.post(url, json=data, headers=headers)
        rate_limiter.update_from_headers(response)

        if response.status_code == 201:
            print(f"Created folder: {folder_name}")
            return True
        elif response.status_code == 400:
            # Folder already exists, ignore error
            print(f"Folder already exists: {folder_name}")
            return True
        else:
            print(f"Failed to create folder '{folder_name}': {response.status_code} - {response.text}")
            return False
    except requests.RequestException as e:
        print(f"Error creating folder '{folder_name}': {e}")
        return False

def get_folder_lookup(username: str, headers: Dict[str, str], rate_limiter: RateLimiter) -> Dict[str, int]:
    """Get all folders and create a name-to-id lookup dictionary"""
    url = f"{API_BASE_URL}/users/{username}/collection/folders"

    rate_limiter.wait_if_needed()

    try:
        response = requests.get(url, headers=headers)
        rate_limiter.update_from_headers(response)

        if response.status_code == 200:
            folders_data = response.json()
            print(folders_data)
            lookup: Dict[str,int] = {}
            for folder in folders_data.get('folders', []):
                lookup[folder['name']] = folder['id']
            print(f"Retrieved {len(lookup)} folders from API")
            rate_limiter.print_status()
            return lookup
        else:
            print(f"Failed to get folders: {response.status_code} - {response.text}")
            sys.exit(1)
    except requests.RequestException as e:
        print(f"Error getting folders: {e}")
        sys.exit(1)

def add_release_to_folder(username: str, folder_id: int, release_id: str, headers: Dict[str, str], rate_limiter: RateLimiter) -> bool:
    """Add a release to a specific folder"""
    url = f"{API_BASE_URL}/users/{username}/collection/folders/{folder_id}/releases/{release_id}"

    rate_limiter.wait_if_needed()

    try:
        response = requests.post(url, headers=headers)
        rate_limiter.update_from_headers(response)

        if response.status_code in [201, 204]:
            return True
        elif response.status_code == 422:
            # Release already in collection
            return True
        else:
            print(f"Failed to add release {release_id} to folder {folder_id}: {response.status_code} - {response.text}")
            return False
    except requests.RequestException as e:
        print(f"Error adding release {release_id} to folder {folder_id}: {e}")
        return False

def process_csv_releases(csv_file: str, username: str, folder_lookup: Dict[str, int], headers: Dict[str, str], rate_limiter: RateLimiter):
    """Process all releases in CSV and add them to appropriate folders"""
    success_count = 0
    error_count = 0

    try:
        with open(csv_file, 'r', encoding='utf-8') as file:
            reader = csv.DictReader(file)
            total_rows = sum(1 for _ in reader)
            file.seek(0)
            reader = csv.DictReader(file)

            for i, row in enumerate(reader, 1):
                folder_name = row['CollectionFolder'].strip()
                release_id = row['release_id'].strip()

                if not release_id:
                    print(f"Row {i}: Missing release_id, skipping")
                    error_count += 1
                    continue

                folder_id = folder_lookup.get(folder_name)
                if folder_id is None:
                    print(f"Row {i}: Folder '{folder_name}' not found in lookup, skipping release {release_id}")
                    error_count += 1
                    continue

                if add_release_to_folder(username, folder_id, release_id, headers, rate_limiter):
                    success_count += 1
                    if success_count % 10 == 0:
                        print(f"Processed {i}/{total_rows} releases ({success_count} successful, {error_count} errors)")
                        rate_limiter.print_status()
                else:
                    error_count += 1

    except FileNotFoundError:
        print(f"Error: CSV file '{csv_file}' not found")
        sys.exit(1)
    except KeyError as e:
        print(f"Error: Required column {e} not found in CSV")
        sys.exit(1)

    print(f"Import complete: {success_count} successful, {error_count} errors")

def main():
    # Parse command line arguments
    parser = argparse.ArgumentParser(
        description='Import Discogs collection CSV to Discogs via API',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Example:
  python import_discogs_collection.py -u martinzen81 -t your_api_token -c discogs-collection.csv
  python import_discogs_collection.py --username martinzen81 --token your_api_token --csv discogs-collection.csv
'''
    )
    parser.add_argument('-u', '--username', required=True, help='Discogs username')
    parser.add_argument('-t', '--token', required=True, help='Discogs API token')
    parser.add_argument('-c', '--csv', default='discogs-collection.csv', help='Path to CSV file (default: discogs-collection.csv)')
    
    args = parser.parse_args()
    
    username = args.username
    api_token = args.token
    csv_file = args.csv

    # Set up headers for API requests
    headers = {
        'Authorization': f'Discogs token={api_token}',
        'User-Agent': f'DiscogsCollectionImporter/1.0 +https://github.com/{username}/discogs-collection-importer',
        'Content-Type': 'application/json'
    }

    # Initialize intelligent rate limiter
    rate_limiter = RateLimiter()

    # CSV file path from command line argument

    print("Step 1: Loading unique folder names from CSV...")
    unique_folders = load_unique_folders(csv_file)
    print(f"Found {len(unique_folders)} unique folders: {sorted(unique_folders)}")

    print("\nStep 2: Getting existing folder lookup table...")
    folder_lookup = get_folder_lookup(username, headers, rate_limiter)
    print(f"Found {len(folder_lookup)} existing folders")

    print("\nStep 3: Creating missing folders via API...")
    existing_folder_names = set(folder_lookup.keys())
    folders_to_create = unique_folders - existing_folder_names

    if folders_to_create:
        print(f"Need to create {len(folders_to_create)} new folders: {sorted(folders_to_create)}")
        for folder_name in sorted(folders_to_create):
            if not create_folder(username, folder_name, headers, rate_limiter):
                print(f"Failed to create folder '{folder_name}'. Terminating script.")
                sys.exit(1)

        # Refresh folder lookup after creating new folders
        print("\nStep 4: Refreshing folder lookup table...")
        folder_lookup = get_folder_lookup(username, headers, rate_limiter)
        print(f"Updated folder lookup with {len(folder_lookup)} total folders")
    else:
        print("All required folders already exist, no need to create any.")

    print("\nStep 5: Processing releases and adding to folders...")
    process_csv_releases(csv_file, username, folder_lookup, headers, rate_limiter)

if __name__ == "__main__":
    main()
